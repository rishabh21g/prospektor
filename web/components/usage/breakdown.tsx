import { BarRow } from '@/components/settings/look'
import { count } from '@/lib/format'
import type { Breakdown } from '@/lib/usage'

/** What the credits went on: one bar per thing that is charged for, largest first, the largest in the flag colour. */
export function BreakdownList({ breakdown }: { breakdown: Breakdown }) {
  const lines = [...breakdown.lines].sort((a, b) => b.credits - a.credits)
  const largest = Math.max(1, breakdown.other, ...lines.map((line) => line.credits))
  if (lines.length === 0 && breakdown.other === 0) return <p className="text-ink-2">Nothing has used credits in this time.</p>
  return (
    <div className="space-y-3">
      <ul>
        {lines.map((line, index) => (
          <li key={line.key}>
            <BarRow label={line.label} value={line.credits} max={largest} figure={count(line.credits)} flag={index === 0} hint={`${count(line.units)} at ${count(line.unitCost)} each`} />
          </li>
        ))}
        {breakdown.other > 0 ? (
          <li>
            <BarRow label="Everything else" value={breakdown.other} max={largest} figure={count(breakdown.other)} hint="paid lookups, or work charged at an earlier cost" />
          </li>
        ) : null}
      </ul>
      <p className="type-hint max-w-[60ch] text-ink-2">
        Worked out from what was counted each day at today&apos;s costs, so the lines can differ slightly from the {count(breakdown.spent)} credits charged. The ledger below is the record.
      </p>
    </div>
  )
}
