'use client'

import { motion } from 'motion/react'

const COAST = 'M210 0C250 60 170 120 232 172S330 236 282 292 196 362 254 424 344 506 300 600H800V0Z'
const INLET = 'M282 292C330 300 380 282 420 300S470 350 430 372 350 356 300 330Z'
const ISLAND = 'M120 330c22-14 52-8 60 10s-10 34-34 34-44-28-26-44Z'

// Found businesses, all on land. [x, y]
const PINS: Array<[number, number]> = [
  [318, 96], [372, 142], [446, 110], [520, 168], [604, 124], [668, 196], [400, 214], [482, 246],
  [566, 262], [640, 312], [356, 420], [430, 446], [512, 410], [598, 378], [690, 430], [380, 520],
  [462, 548], [548, 500], [630, 540], [716, 300],
]

const range = (from: number, to: number, step: number) => Array.from({ length: Math.floor((to - from) / step) + 1 }, (_, index) => from + index * step)

/** A made-up stretch of coast with streets and the businesses found on it. Decorative. */
export function HeroMap({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 800 600" aria-hidden="true" className={className} preserveAspectRatio="xMidYMid slice">
      <defs>
        <clipPath id="lp-land">
          <path d={COAST} />
        </clipPath>
      </defs>
      <path d={COAST} className="fill-pine-raised" />
      <path d={ISLAND} className="fill-pine-raised" />
      <g clipPath="url(#lp-land)" className="stroke-cream/[0.07]" fill="none">
        <g transform="rotate(-14 500 300)" strokeWidth="0.75">
          {range(-200, 1000, 36).map((x) => (
            <line key={`v${x}`} x1={x} y1={-200} x2={x} y2={800} />
          ))}
          {range(-200, 800, 30).map((y) => (
            <line key={`h${y}`} x1={-200} y1={y} x2={1000} y2={y} />
          ))}
        </g>
        <path d="M250 40C400 90 560 70 800 130M300 250C460 230 600 290 800 250M260 480C420 450 600 520 800 470M520 0C500 200 560 400 500 600" strokeWidth="2.5" className="stroke-cream/[0.1]" />
      </g>
      <path d={INLET} className="fill-pine" />
      <path d={COAST} fill="none" strokeWidth="1.25" className="stroke-cream/[0.16]" />
      <path d={ISLAND} fill="none" strokeWidth="1.25" className="stroke-cream/[0.16]" />
      {PINS.map(([x, y], index) => (
        <motion.g key={`${x}-${y}`} initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.3, delay: 0.3 + index * 0.03 }}>
          <circle cx={x} cy={y} r="8" className="fill-coral/20" />
          <circle cx={x} cy={y} r="3.5" className="fill-coral" />
        </motion.g>
      ))}
    </svg>
  )
}
