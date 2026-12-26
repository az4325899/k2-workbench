/** Positions use thumbnail metadata, not measured DOM nodes. Each lane is ordered
 * vertically, so scrolling can locate the visible cards without scanning the library. */
type Work = { id: number; w: number; h: number }
export type CardBox = { index: number; lane: number; row: number; top: number; left: number; width: number; height: number }
export function layoutGallery(items: Work[], width: number, columns: number, gap: number, masonry: boolean, crop: boolean) {
  const lanes = Array.from({ length: columns }, () => [] as CardBox[])
  const bottom = lanes.map(() => 0)
  const cardWidth = Math.max(1, (width - gap * (columns - 1)) / columns)
  const boxes: CardBox[] = []
  const index = new Map<number, number>()
  let rowTop = 0
  for (const [i, im] of items.entries()) {
    index.set(im.id, i)
    const column = masonry ? bottom.indexOf(Math.min(...bottom)) : i % columns
    if (!masonry && !column) rowTop = Math.max(...bottom)
    const top = masonry ? bottom[column]! : rowTop
    const ratio = im.w > 0 && im.h > 0 ? im.h / im.w : 4 / 3
    const height = Math.max(1, cardWidth * (crop ? 4 / 3 : ratio))
    const lane = lanes[column]!
    const box = { index: i, lane: column, row: lane.length, top, height, left: column * (cardWidth + gap), width: cardWidth }
    boxes.push(box)
    lane.push(box)
    bottom[column] = top + height + gap
  }
  return { boxes, lanes, index, height: Math.max(0, Math.max(...bottom) - gap) }
}

function firstVisible(lane: CardBox[], top: number) {
  let lo = 0, hi = lane.length
  while (lo < hi) {
    const mid = (lo + hi) >>> 1
    const card = lane[mid]!
    if (card.top + card.height <= top) lo = mid + 1
    else hi = mid
  }
  return lo
}

export function inViewport(lanes: CardBox[][], top: number, bottom: number) {
  const visible: CardBox[] = []
  for (const lane of lanes) {
    for (let i = firstVisible(lane, top); i < lane.length && lane[i]!.top < bottom; i++) visible.push(lane[i]!)
  }
  return visible.sort((a, b) => a.index - b.index)
}

export function moveCard(lanes: CardBox[][], card: CardBox, key: string) {
  if (key === 'ArrowUp' || key === 'ArrowDown') {
    return lanes[card.lane]?.[card.row + (key === 'ArrowUp' ? -1 : 1)]?.index ?? card.index
  }
  // Single-column and row-boundary navigation keeps the gallery's previous/next shortcuts.
  const delta = key === 'ArrowLeft' ? -1 : 1
  const adjacent = lanes[card.lane + delta]
  if (!adjacent?.length) return card.index + delta
  const next = adjacent[firstVisible(adjacent, card.top)]
  return next && next.top < card.top + card.height ? next.index : card.index + delta
}

export function selectionStats(items: { id: number; rating: number; fav: number }[], selection: Set<number>) {
  const favorites: number[] = []
  let rating: number | undefined
  for (const item of items) {
    if (!selection.has(item.id)) continue
    const n = Number(item.rating || 0)
    if (rating === undefined) rating = n
    else if (rating !== n) rating = -1
    if (item.fav) favorites.push(item.id)
  }
  return { favorites, rating: rating ?? -1, allFavorites: !!selection.size && favorites.length === selection.size }
}
