'use client'

// A client module: an <a> made in a server component reaches asChild as a lazy reference and fails to hydrate.
import type { ReactNode } from 'react'
import { Button } from '@/components/wensity/button'
import { cn } from '@/lib/utils'

interface PillLinkProps {
  href: string
  variant?: 'solid' | 'outline' | 'ghost'
  size?: 'sm' | 'lg'
  external?: boolean
  className?: string
  'aria-label'?: string
  children: ReactNode
}

/** Wensity's button as a link, shaped as a pill. Colours come from the section's tone. */
export function PillLink({ href, variant = 'solid', size = 'lg', external = false, className, children, 'aria-label': label }: PillLinkProps) {
  return (
    <Button
      asChild
      variant={variant === 'solid' ? 'default' : variant}
      size={size === 'lg' ? 'lg' : 'sm'}
      className={cn('rounded-full', size === 'lg' ? 'h-11 px-5 text-[15px]' : 'h-8 px-4 text-sm', className)}
    >
      <a href={href} aria-label={label} {...(external ? { target: '_blank', rel: 'noopener noreferrer' } : {})}>
        {children}
      </a>
    </Button>
  )
}
