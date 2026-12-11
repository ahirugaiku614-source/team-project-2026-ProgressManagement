/** after_id tracks only acknowledged GET pages; optimistic POSTs may arrive first. */
export function messageTimeline() {
  let byId = new Map()
  let after = null
  return {
    query() {
      return after === null ? '?limit=50' : `?after_id=${after}&limit=100`
    },
    merge(rows, forward = false) {
      for (const row of rows) byId.set(row.id, row)
      if (forward) after = Math.max(after ?? 0, ...rows.map(row => row.id))
      return Array.from(byId.values()).sort((a, b) => a.id - b.id)
    }
  }
}
