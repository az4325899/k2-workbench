import { nextTick, onUnmounted, watch, type Ref } from 'vue'

const FOCUSABLE = 'button:not([disabled]),select:not([disabled]),input:not([disabled]),textarea:not([disabled]),a[href],[tabindex]:not([tabindex="-1"])'

/** 弹窗打开时把焦点移进面板、Tab 限制在内部、Esc 关闭，关闭后焦点回到原触发按钮。 */
export function useDialogFocus(open: Ref<boolean>, panel: Ref<HTMLElement | undefined>, close: () => void) {
  let previous: HTMLElement | null = null
  let active = false

  function onKey(event: KeyboardEvent) {
    if (!active || event.isComposing || event.defaultPrevented) return
    if (event.key === 'Escape' && (event.target as HTMLElement)?.closest?.('.track input.num')) return
    if (event.key === 'Escape') {
      event.stopPropagation()
      close()
      return
    }
    if (event.key !== 'Tab' || !panel.value) return
    const items = [...panel.value.querySelectorAll<HTMLElement>(FOCUSABLE)]
      .filter(el => el.offsetParent !== null)
    if (!items.length) return
    const first = items[0]!
    const last = items[items.length - 1]!
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault()
      last.focus()
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault()
      first.focus()
    }
  }

  watch(open, async value => {
    if (value === active) return
    active = value
    if (value) {
      previous = document.activeElement as HTMLElement | null
      document.addEventListener('keydown', onKey, true)
      await nextTick()
      const target = panel.value?.querySelector<HTMLElement>('[autofocus]')
        || panel.value?.querySelector<HTMLElement>(FOCUSABLE)
      target?.focus()
    } else {
      document.removeEventListener('keydown', onKey, true)
      if (previous?.isConnected) previous.focus()
      previous = null
    }
  }, { immediate: true })

  // 弹窗常用 v-if 挂载：关闭时组件先卸载，watch 可能已停止，这里补一次焦点归还
  onUnmounted(() => {
    document.removeEventListener('keydown', onKey, true)
    if (active && previous?.isConnected) previous.focus()
    previous = null
  })
}
