/* A page that is mostly a table, while its server fetch runs: the header, the toolbar, then rows.
   Static blocks, and nothing for the first 150ms, so a fast answer shows no skeleton. */
export function TablePageLoading({ rows = 10 }: { rows?: number }) {
  return (
    <div aria-busy="true" aria-label="Loading" className="appear-late">
      <div className="border-b border-line px-4 pb-4 pt-5 sm:px-6">
        <div className="mb-2 h-4 w-20 rounded-full bg-paper-sunk" />
        <div className="h-9 w-48 max-w-full rounded-control bg-paper-sunk" />
      </div>
      <div className="flex flex-wrap items-center gap-2 px-4 pb-3 pt-6 sm:px-6">
        <div className="h-9 w-full rounded-control bg-paper-sunk sm:w-64" />
        <div className="h-8 w-24 rounded-full bg-paper-sunk" />
        <div className="h-8 w-24 rounded-full bg-paper-sunk" />
      </div>
      <div className="h-9 border-y border-line bg-paper-sunk" />
      {Array.from({ length: rows }, (_, index) => (
        <div key={index} className="flex h-[52px] items-center gap-6 border-b border-line px-3">
          <div className="h-3 w-40 rounded-full bg-paper-sunk" />
          <div className="h-3 w-56 rounded-full bg-paper-sunk max-sm:hidden" />
          <div className="h-3 w-32 rounded-full bg-paper-sunk max-sm:hidden" />
        </div>
      ))}
    </div>
  )
}
