import { ENRICH } from './content'
import { Feature } from './feature'
import { Waterfall } from './waterfall'

export function Enrich() {
  return (
    <Feature copy={ENRICH} tone="pine">
      <Waterfall />
    </Feature>
  )
}
