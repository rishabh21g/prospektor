'use client'

import Link from 'next/link'
import { buttonVariants, type ButtonSize, type ButtonVariant } from '@/components/wensity/button'
import { cn } from '@/lib/utils'

interface LinkButtonProps extends Omit<React.ComponentProps<typeof Link>, 'className'> {
  variant?: ButtonVariant
  size?: ButtonSize
  className?: string
}

/** A Wensity button that is a real link, usable from server components. A pill, as every button is. */
export function LinkButton({ variant, size, className, ...props }: LinkButtonProps) {
  return <Link className={buttonVariants({ variant, size, className: cn(variant !== 'link' && 'rounded-full', className) })} {...props} />
}
