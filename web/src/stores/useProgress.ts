// ComfyUI /ws 进度订阅：节点、步数、潜空间预览（方案 §1.5-2）
import { reactive } from 'vue'

export const P = reactive({
  step: 0,
  total: 0,
  node: '',
  preview: '' as string,
  pid: '' as string,      // 当前 executing 的 prompt_id
  online: false,
})

let ws: WebSocket | null = null
let retry = 0
const listeners = new Set<(m: any) => void>()

export function onProgress(fn: (m: any) => void) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

let clientId = ''
let expectedPid = ''

/** 告诉进度订阅当前该看哪个 prompt：其它 prompt 的预览帧直接丢弃，避免取景器显示别的图 */
export function expectPrompt(pid: string) {
  expectedPid = pid || ''
}

/**
 * ComfyUI 只把某个 prompt 的进度推给「提交时用的 clientId」对应的 socket，
 * 所以浏览器必须用后端同一个 clientId 连接，才能真正收到步数与预览。
 */
export function setClientId(id: string) {
  if (id && id !== clientId) {
    clientId = id
    try { ws?.close() } catch { /* ignore */ }
    ws = null
    connectWS()
  }
}

function wsUrl() {
  // 走同源后端代理：浏览器直连 8188 会被 ComfyUI 的 Origin 校验挡掉（403）
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
  const id = clientId || 'krea-studio-' + Math.random().toString(16).slice(2, 8)
  return `${proto}//${location.host}/ws?clientId=${encodeURIComponent(id)}`
}

export function connectWS() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return
  let socket: WebSocket
  try {
    socket = new WebSocket(wsUrl())
    ws = socket
  } catch {
    return
  }
  socket.binaryType = 'arraybuffer'

  socket.onopen = () => { if (ws === socket) { P.online = true; retry = 0 } }
  socket.onclose = () => {
    if (ws !== socket) return
    P.online = false
    ws = null
    const wait = Math.min(15000, 1000 * 2 ** Math.min(retry++, 4))
    setTimeout(connectWS, wait)
  }
  socket.onerror = () => { try { socket.close() } catch { /* ignore */ } }

  socket.onmessage = ev => {
    if (ws !== socket) return
    // 二进制帧（实测 2026-11-28，本机 ComfyUI）：
    //   1 = PREVIEW_IMAGE                  → [u32 type][u32 图片类型][图片字节]
    //   4 = PREVIEW_IMAGE_WITH_METADATA    → [u32 type][u32 meta长度][meta JSON][图片字节]
    // 旧代码只切 4 字节，会把 4 字节图片类型留在 JPEG 前面，浏览器无法解码。
    if (ev.data instanceof ArrayBuffer) {
      if (document.hidden || (expectedPid && P.pid && P.pid !== expectedPid)) return
      const buf = ev.data as ArrayBuffer
      const view = new DataView(buf)
      const put = (start: number, mime: string) => {
        if (buf.byteLength <= start + 4) return
        if (P.preview) URL.revokeObjectURL(P.preview)
        P.preview = URL.createObjectURL(new Blob([buf.slice(start)], { type: mime }))
      }
      const kind = view.byteLength >= 4 ? view.getUint32(0) : 0
      if (kind === 4 && view.byteLength > 8) {
        const metaLen = view.getUint32(4)
        const imgStart = 8 + metaLen
        let mime = 'image/jpeg'
        if (metaLen > 0 && buf.byteLength >= 8 + metaLen) {
          try {
            const meta = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 8, metaLen)))
            if (meta?.image_type === 'image/png') mime = 'image/png'
          } catch { /* 元数据损坏不影响图片 */ }
        }
        put(imgStart, mime)
      } else if (kind === 1 && view.byteLength > 8) {
        put(8, view.getUint32(4) === 2 ? 'image/png' : 'image/jpeg')
      }
      return
    }
    let msg: any
    try { msg = JSON.parse(ev.data) } catch { return }
    const { type, data } = msg
    if (type === 'execution_start') { P.pid = data?.prompt_id || ''; resetProgress() }
    if (type === 'progress') {
      if (data?.prompt_id && P.pid !== data.prompt_id) {
        P.pid = data.prompt_id
        resetProgress()
      }
      P.step = data?.value ?? 0
      P.total = data?.max ?? P.total
      P.node = String(data?.node ?? P.node)
    }
    if (type === 'executing') {
      if (data?.prompt_id) P.pid = data.prompt_id
      if (data?.node === null) resetProgress()
      else if (String(data?.node ?? '') !== P.node) {
        P.step = 0; P.total = 0
        P.node = String(data?.node ?? '')
      }
    }
    if (type === 'execution_cached' && data?.prompt_id) P.pid = data.prompt_id
    if (['execution_success', 'execution_error', 'execution_interrupted'].includes(type)) resetProgress()
    listeners.forEach(fn => fn(msg))
  }
}

export function clearPreview() {
  if (P.preview) {
    try { URL.revokeObjectURL(P.preview) } catch { /* ignore */ }
  }
  P.preview = ''
}

export function resetProgress() {
  P.step = 0; P.total = 0; P.node = ''
  clearPreview()
}
