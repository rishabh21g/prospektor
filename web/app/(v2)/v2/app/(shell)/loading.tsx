/* Shaped like a page: the header's eyebrow and title, then a card of lines. Static blocks, no
   shimmer, and nothing at all for the first 150ms, so a fast answer shows no skeleton. */
export default function ShellLoading() {
  return (
    <div aria-busy="true" aria-label="Loading" className="appear-late">
      <div className="border-b border-line px-4 pb-4 pt-5 sm:px-6">
        <div className="mb-2 h-4 w-20 rounded-full bg-paper-sunk" />
        <div className="h-9 w-56 max-w-full rounded-control bg-paper-sunk" />
      </div>
      <div className="px-4 py-8 sm:px-6">
        <div className="max-w-[720px] space-y-3 rounded-float border border-line bg-paper-raised p-6">
          <div className="h-7 w-80 max-w-full rounded-control bg-paper-sunk" />
          <div className="h-4 w-64 max-w-full rounded-full bg-paper-sunk" />
          <div className="h-4 w-52 max-w-full rounded-full bg-paper-sunk" />
        </div>
      </div>
    </div>
  )
}
