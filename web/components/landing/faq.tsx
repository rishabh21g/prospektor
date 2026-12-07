import { Plus } from '@phosphor-icons/react/dist/ssr'
import { Accordion, AccordionContent, AccordionItem, AccordionTrigger } from '@/components/wensity/accordion'
import { FAQ_COPY, QUESTIONS } from './content'
import { Reveal } from './reveal'
import { Eyebrow, Headline, Section } from './section'

/** Five questions, numbered, one open at a time. The accordion's chevron gives way to a thin plus. */
export function Faq() {
  return (
    <Section id={FAQ_COPY.id} tone="cream" labelledBy={`${FAQ_COPY.id}-title`}>
      <div className="lp-container grid gap-10 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)] lg:gap-16">
        <Reveal>
          <Eyebrow className="mb-4">{FAQ_COPY.eyebrow}</Eyebrow>
          <Headline copy={FAQ_COPY} id={`${FAQ_COPY.id}-title`} />
        </Reveal>
        <Reveal delay={0.06}>
          <Accordion variant="faq" className="border-t border-line">
            {QUESTIONS.map((question, index) => (
              <AccordionItem key={question.id} value={question.id} className="border-line last:border-b">
                <AccordionTrigger className="group gap-4 rounded-none px-0 py-6 text-[1.375rem] font-normal leading-7 tracking-[-0.02em] [&>span:last-child]:hidden">
                  <span className="flex items-baseline gap-6">
                    <span className="tabular w-5 shrink-0 font-mono text-[13px] text-ink-2">{String(index + 1).padStart(2, '0')}</span>
                    <span className="flex-1">{question.ask}</span>
                    <Plus aria-hidden="true" weight="light" className="size-5 shrink-0 self-center text-ink-2 transition-transform duration-200 group-data-[panel-open]:rotate-45" />
                  </span>
                </AccordionTrigger>
                <AccordionContent className="pl-11 pr-10 [&>div]:px-0 [&>div]:text-base [&>div]:leading-7">{question.answer}</AccordionContent>
              </AccordionItem>
            ))}
          </Accordion>
        </Reveal>
      </div>
    </Section>
  )
}
