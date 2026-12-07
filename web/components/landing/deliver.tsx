import { DELIVER } from './content'
import { DeliverDiagram } from './deliver-diagram'
import { Feature } from './feature'

export function Deliver() {
  return (
    <Feature copy={DELIVER} tone="sheet">
      <DeliverDiagram />
    </Feature>
  )
}
