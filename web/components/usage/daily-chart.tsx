'use client'

import { useState } from 'react'
import { Bar, BarChart, CartesianGrid, Cell, XAxis, YAxis } from 'recharts'
import { useReducedMotion } from 'motion/react'
import { Button } from '@/components/wensity/button'
import { ChartContainer, ChartTooltip, ChartTooltipContent } from '@/components/wensity/chart'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/settings/look'
import { count, credits } from '@/lib/format'
import { shortDay, type DayValue } from '@/lib/usage'

// One series in ink; today's bar alone is in the flag colour, so the chart needs no legend.
const CONFIG = { value: { label: 'Credits used', color: 'var(--ink)' } }

const TICK = { fill: 'var(--ink-3)', fontSize: 11, fontFamily: 'var(--font-mono)', fontVariantNumeric: 'tabular-nums' as const }

const LONG_DAY = new Intl.DateTimeFormat('en-GB', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })
const longDay = (day: string) => LONG_DAY.format(new Date(`${day}T00:00:00Z`))

function DaysTable({ days }: { days: DayValue[] }) {
  return (
    <div className="max-h-72 overflow-y-auto">
      <Table density="compact">
        <TableHeader>
          <TableRow>
            <TableHead>Day</TableHead>
            <TableHead className="text-right">Credits used</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {[...days].reverse().map((entry) => (
            <TableRow key={entry.day}>
              <TableCell className="text-ink-2">{longDay(entry.day)}</TableCell>
              <TableCell className="tabular text-right font-mono text-[0.75rem] text-ink">{count(entry.value)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  )
}

/** Credits used per day: bars in ink on a baseline, a value on hover or focus, and the same numbers as a table. */
export function DailyChart({ days }: { days: DayValue[] }) {
  const reduced = useReducedMotion()
  const [asTable, setAsTable] = useState(false)
  const total = days.reduce((sum, entry) => sum + entry.value, 0)
  const busiest = days.reduce((best, entry) => (entry.value > best.value ? entry : best), days[0])
  const summary = total === 0 ? `No credits were used in the last ${days.length} days.` : `${credits(total)} used in the last ${days.length} days. The busiest day was ${longDay(busiest.day)}, with ${count(busiest.value)}.`

  return (
    <div className="space-y-3">
      <div className="flex items-start justify-between gap-4">
        <p className="text-ink-2">{summary}</p>
        <Button variant="outline" size="sm" aria-pressed={asTable} onClick={() => setAsTable((shown) => !shown)} className="shrink-0">
          {asTable ? 'Show the chart' : 'Show as a table'}
        </Button>
      </div>
      {asTable ? (
        <DaysTable days={days} />
      ) : (
        <ChartContainer config={CONFIG} height={220} role="img" aria-label={`Credits used per day. ${summary}`}>
          <BarChart data={days} margin={{ top: 8, right: 4, left: 0, bottom: 0 }} barCategoryGap={2} accessibilityLayer>
            <CartesianGrid vertical={false} stroke="var(--line)" />
            <XAxis dataKey="day" tickLine={false} axisLine={{ stroke: 'var(--line-strong)' }} tick={TICK} tickMargin={8} minTickGap={28} interval="preserveStartEnd" tickFormatter={shortDay} />
            <YAxis tickLine={false} axisLine={false} tick={TICK} tickMargin={4} width={44} allowDecimals={false} tickCount={4} tickFormatter={(value: number) => count(value)} />
            <ChartTooltip
              cursor={{ fill: 'var(--paper-sunk)' }}
              content={<ChartTooltipContent labelFormatter={(label) => longDay(String(label))} valueFormatter={(value) => count(Number(value))} />}
            />
            <Bar dataKey="value" fill="var(--color-value)" radius={[4, 4, 0, 0]} maxBarSize={24} isAnimationActive={!reduced} animationDuration={200} animationEasing="ease-out">
              {days.map((entry, index) => (
                <Cell key={entry.day} fill={index === days.length - 1 ? 'var(--flag)' : 'var(--color-value)'} />
              ))}
            </Bar>
          </BarChart>
        </ChartContainer>
      )}
    </div>
  )
}
