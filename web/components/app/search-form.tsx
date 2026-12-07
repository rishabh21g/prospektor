'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { Alert } from '@/components/wensity/alert'
import { Button } from '@/components/wensity/button'
import { Input } from '@/components/wensity/input'
import { Switch } from '@/components/wensity/switch'
import { ApiError, unitCost, type SearchParams, type SearchRequest } from '@/lib/app/api'
import { count, credits } from '@/lib/app/format'
import { cn } from '@/lib/utils'
import { PageHead, Panel, PanelTitle, PrimaryButton, TextArea } from './bits'
import { useApp } from './session'

const PREFILL_KEY = 'prospektor.prefill'
const DEFAULT_TONE = 'friendly and professional'
const LAT_LNG = /^\s*-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?\s*$/

interface FormValues {
  category: string
  region: string
  radius: string
  limit: string
  crawl: boolean
  includePersonal: boolean
  verify: boolean
  onlyVerified: boolean
  icp: string
  offer: string
  tone: string
}

const EMPTY: FormValues = {
  category: '',
  region: '',
  radius: '',
  limit: '50',
  crawl: true,
  includePersonal: false,
  verify: false,
  onlyVerified: false,
  icp: '',
  offer: '',
  tone: DEFAULT_TONE,
}

/** Hands a past search's settings to the form, for "search again". */
export function prefillSearch(params: SearchParams, overrides: Partial<FormValues> = {}) {
  const values: FormValues = {
    category: params.category,
    region: params.region,
    radius: params.radius_km ? String(params.radius_km) : '',
    limit: params.limit ? String(params.limit) : '',
    crawl: params.crawl,
    includePersonal: params.include_personal,
    verify: Boolean(params.verify || params.only_verified),
    onlyVerified: Boolean(params.only_verified),
    icp: params.icp ?? '',
    offer: params.offer ?? '',
    tone: params.tone || DEFAULT_TONE,
    ...overrides,
  }
  try {
    window.sessionStorage.setItem(PREFILL_KEY, JSON.stringify(values))
  } catch {
    // Without storage the form simply opens empty.
  }
}

function readPrefill(): FormValues {
  try {
    const raw = window.sessionStorage.getItem(PREFILL_KEY)
    if (!raw) return EMPTY
    return { ...EMPTY, ...(JSON.parse(raw) as Partial<FormValues>) }
  } catch {
    return EMPTY
  }
}

type Errors = Partial<Record<'category' | 'region' | 'radius' | 'limit' | 'icp' | 'tone', string>>

function validate(values: FormValues): Errors {
  const errors: Errors = {}
  if (!values.category.trim()) errors.category = 'Say what kind of business to look for.'
  if (!values.region.trim()) errors.region = 'Say where to look.'
  const radius = values.radius.trim() === '' ? null : Number(values.radius)
  if (radius !== null && !(radius > 0)) errors.radius = 'The radius must be more than 0 km.'
  if (radius === null && LAT_LNG.test(values.region)) errors.radius = 'A latitude,longitude region needs a radius.'
  const limit = values.limit.trim() === '' ? null : Number(values.limit)
  if (limit !== null && (!Number.isInteger(limit) || limit < 1)) errors.limit = 'The limit must be a whole number, 1 or more.'
  if (values.icp.trim() && !values.crawl) errors.icp = 'Scoring reads each business website, so turn on "Read each business website" above.'
  if (values.icp.length > 4000) errors.icp = `Keep this under 4,000 characters (now ${count(values.icp.length)}).`
  if (values.icp.trim() && !values.tone.trim()) errors.tone = 'Give a tone, or put the default back.'
  return errors
}

function toRequest(values: FormValues, withScoring: boolean, withVerify: boolean): SearchRequest {
  const scoring = withScoring && values.icp.trim() !== ''
  const request: SearchRequest = {
    category: values.category.trim(),
    region: values.region.trim(),
    radius_km: values.radius.trim() === '' ? null : Number(values.radius),
    limit: values.limit.trim() === '' ? null : Number(values.limit),
    crawl: values.crawl,
    include_personal: values.includePersonal,
  }
  if (scoring) {
    request.icp = values.icp.trim()
    request.offer = values.offer.trim() || null
    request.tone = values.tone.trim() || DEFAULT_TONE
  }
  if (withVerify && values.verify) {
    request.verify = true
    request.only_verified = values.onlyVerified
  }
  return request
}

/* Server field names to the form's. */
const FIELD_OF: Record<string, keyof Errors> = { category: 'category', region: 'region', radius_km: 'radius', limit: 'limit', icp: 'icp', tone: 'tone' }

interface Failure {
  title: string
  message: string
  /** What the user can drop to get past a 503. */
  without?: 'scoring' | 'verification'
  topUp?: boolean
}

function explain(error: ApiError, scoring: boolean): Failure {
  switch (error.status) {
    case 401:
      return { title: 'Your API key was rejected', message: 'It may have been revoked since you connected. Disconnect and paste a current key.' }
    case 402:
      return { title: 'Not enough credits', message: error.message, topUp: true }
    case 503:
      return /verif/i.test(error.message) && !/^Scoring/i.test(error.message)
        ? { title: 'Email verification is not available on this server', message: error.message, without: 'verification' }
        : { title: 'Scoring is not available on this server', message: error.message, without: scoring ? 'scoring' : undefined }
    case 422:
      return { title: 'The search was not accepted', message: error.message }
    case 0:
      return { title: 'The API did not answer', message: error.message }
    default:
      return { title: 'The search could not be started', message: error.message }
  }
}

export function SearchForm() {
  const { api, me, refreshMe } = useApp()
  const router = useRouter()
  const [values, setValues] = useState<FormValues>(readPrefill)
  const [errors, setErrors] = useState<Errors>({})
  const [failure, setFailure] = useState<Failure | null>(null)
  const [busy, setBusy] = useState(false)

  // The prefill is for one visit: clear it once the form has taken it.
  useEffect(() => {
    try {
      window.sessionStorage.removeItem(PREFILL_KEY)
    } catch {
      // Nothing was stored.
    }
  }, [])

  const canVerify = me.costs.per_verified_email !== undefined
  const scoring = values.icp.trim() !== ''
  const verifying = canVerify && values.verify
  const unit = unitCost(me.costs, scoring, verifying)
  const limit = values.limit.trim() === '' ? null : Number(values.limit)
  const validLimit = limit !== null && Number.isInteger(limit) && limit >= 1 ? limit : null
  const affordable = unit > 0 ? Math.floor(me.balance / unit) : Infinity
  const wanted = validLimit === null ? me.balance : validLimit * unit
  const reserve = Math.min(wanted, me.balance)
  const leadsCap = validLimit === null ? affordable : Math.min(validLimit, affordable)
  const broke = unit > 0 && me.balance < unit

  function set<K extends keyof FormValues>(name: K, value: FormValues[K]) {
    setValues((current) => ({ ...current, [name]: value }))
    setErrors((current) => (name in current ? { ...current, [name]: undefined } : current))
  }

  async function start(withScoring = true, withVerify = true) {
    const found = validate(withScoring ? values : { ...values, icp: '' })
    setErrors(found)
    if (Object.values(found).some(Boolean)) {
      setFailure(null)
      return
    }
    setBusy(true)
    setFailure(null)
    try {
      const job = await api.startSearch(toRequest(values, withScoring, canVerify && withVerify))
      refreshMe()
      router.push(`/app/searches/${job.id}`)
    } catch (caught) {
      const error = caught instanceof ApiError ? caught : new ApiError(0, 'Something went wrong while starting the search.')
      if (error.status === 422) {
        const mapped: Errors = {}
        for (const [field, message] of Object.entries(error.fields)) {
          const name = FIELD_OF[field]
          if (name) mapped[name] = message
        }
        setErrors(mapped)
      }
      if (error.status === 401 || error.status === 402) refreshMe()
      setFailure(explain(error, scoring))
      setBusy(false)
    }
  }

  return (
    <>
      <PageHead title="New search">
        Name a kind of business and a place. Each search returns a deduplicated list with website, phone and email, and where each
        value came from.
      </PageHead>

      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault()
          void start()
        }}
        className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_22rem]"
      >
        <div className="space-y-5">
          <Panel className="space-y-4 p-4 sm:p-5">
            <div className="grid gap-4 sm:grid-cols-2">
              <Input
                label="Category"
                name="category"
                placeholder="dentist"
                autoComplete="off"
                value={values.category}
                onChange={(event) => set('category', event.target.value)}
                error={errors.category}
                hint="A kind of business. Separate several with commas."
              />
              <Input
                label="Region"
                name="region"
                placeholder="Austin, Texas"
                autoComplete="off"
                value={values.region}
                onChange={(event) => set('region', event.target.value)}
                error={errors.region}
                hint="A place name, or latitude,longitude with a radius."
              />
              <Input
                label="Radius in km (optional)"
                name="radius"
                type="number"
                inputMode="decimal"
                min={0}
                step="any"
                placeholder="Whole region"
                value={values.radius}
                onChange={(event) => set('radius', event.target.value)}
                error={errors.radius}
                hint="Measured from the centre of the region."
                inputClassName="readout"
              />
              <Input
                label="Limit"
                name="limit"
                type="number"
                inputMode="numeric"
                min={1}
                step={1}
                placeholder="No limit"
                value={values.limit}
                onChange={(event) => set('limit', event.target.value)}
                error={errors.limit}
                hint="Keeps the most reliable records first. Empty means no limit."
                inputClassName="readout"
              />
            </div>

            <div className="space-y-3.5 border-t border-line-soft pt-4">
              <Switch
                label="Read each business website"
                description="Looks for emails and phones the dataset does not have, and confirms the ones it does. Takes a few seconds per site."
                checked={values.crawl}
                onCheckedChange={(checked) => set('crawl', checked)}
              />
              <Switch
                label="Keep personal-looking emails"
                description="Addresses such as jane.smith@ are left out unless you turn this on."
                checked={values.includePersonal}
                onCheckedChange={(checked) => set('includePersonal', checked)}
              />
              {canVerify ? (
                <>
                  <Switch
                    label="Verify email addresses"
                    description={`Asks a verifier whether each address can receive mail. Adds ${credits(me.costs.per_verified_email ?? 0)} per lead.`}
                    checked={values.verify}
                    onCheckedChange={(checked) => setValues((current) => ({ ...current, verify: checked, onlyVerified: checked && current.onlyVerified }))}
                  />
                  {values.verify ? (
                    <Switch
                      label="Keep only verified addresses"
                      description="Drops every address the verifier did not accept."
                      checked={values.onlyVerified}
                      onCheckedChange={(checked) => set('onlyVerified', checked)}
                    />
                  ) : null}
                </>
              ) : null}
            </div>
          </Panel>

          <Panel className="space-y-4 p-4 sm:p-5">
            <div>
              <PanelTitle>Score against your ideal customer (optional)</PanelTitle>
              <p className="mt-1 text-[13px] leading-relaxed text-text-1">
                Describe who you want and each lead gets a score from 0 to 100 with the reasons, and the best ones get a drafted opening
                line. Adds {credits(me.costs.per_scored_lead)} per scored lead.
              </p>
            </div>
            <TextArea
              label="Ideal customer"
              name="icp"
              placeholder="Independent family dental practices with two to six dentists that do not offer online booking."
              value={values.icp}
              onChange={(event) => set('icp', event.target.value)}
              error={errors.icp}
              maxLength={4000}
            />
            {scoring ? (
              <div className="grid gap-4 sm:grid-cols-2">
                <TextArea
                  label="What you sell (optional)"
                  name="offer"
                  placeholder="Online booking software for dental practices."
                  value={values.offer}
                  onChange={(event) => set('offer', event.target.value)}
                  hint="Used to write the opening lines."
                  maxLength={4000}
                  className="min-h-20"
                />
                <Input
                  label="Tone of the opening lines"
                  name="tone"
                  value={values.tone}
                  onChange={(event) => set('tone', event.target.value)}
                  error={errors.tone}
                  maxLength={200}
                />
              </div>
            ) : null}
          </Panel>
        </div>

        <Panel className="lg:sticky lg:top-20">
          <div className="space-y-3 p-4 sm:p-5">
            <PanelTitle>What this search may cost</PanelTitle>
            <dl className="space-y-2 text-[13px]" data-testid="cost">
              <CostLine label="Each lead returned" value={credits(me.costs.per_lead)} />
              {scoring ? <CostLine label="Each lead scored" value={`+ ${credits(me.costs.per_scored_lead)}`} /> : null}
              {verifying ? <CostLine label="Email verification, per lead" value={`+ ${credits(me.costs.per_verified_email ?? 0)}`} /> : null}
              <CostLine label="Leads, at most" value={Number.isFinite(leadsCap) ? count(leadsCap) : 'no cap'} />
              <div className="flex items-baseline justify-between gap-4 border-t border-line-soft pt-2.5">
                <dt className="font-medium text-text-0">Reserved now, at most</dt>
                <dd className="readout text-base font-semibold text-text-0" data-testid="cost-reserve">
                  {credits(reserve)}
                </dd>
              </div>
              <CostLine label="Your balance" value={credits(me.balance)} muted />
            </dl>

            {broke ? (
              <Alert
                variant="error"
                density="compact"
                className="shadow-none"
                title="Not enough credits"
                description={`One lead in this search costs ${credits(unit)} and your balance is ${count(me.balance)}. Ask your operator for a top-up.`}
              />
            ) : validLimit === null ? (
              <p className="text-[12.5px] leading-relaxed text-text-1">
                With no limit the whole balance is held until this search ends, so no other search can start meanwhile. Set a limit to
                keep credits free.
              </p>
            ) : validLimit * unit > me.balance ? (
              <p className="text-[12.5px] leading-relaxed text-text-1">
                Your balance covers {count(affordable)} of the {count(validLimit)} leads asked for, so the search stops at {count(affordable)}.
              </p>
            ) : null}

            <p className="text-[12.5px] leading-relaxed text-text-1">
              You pay only for leads that come back
              {scoring ? ', and for scoring only where a lead could be scored' : ''}. The rest of the reservation is returned when the
              search ends, and a failed search costs nothing.
            </p>
          </div>

          <div className="space-y-3 border-t border-line p-4 sm:p-5">
            {failure ? (
              <Alert variant="error" density="compact" className="shadow-none" title={failure.title} description={failure.message}>
                {failure.without === 'scoring' ? (
                  <Button variant="outline" size="sm" className="mt-2" onClick={() => void start(false, true)}>
                    Start without scoring
                  </Button>
                ) : null}
                {failure.without === 'verification' ? (
                  <Button variant="outline" size="sm" className="mt-2" onClick={() => void start(true, false)}>
                    Start without verification
                  </Button>
                ) : null}
                {failure.topUp ? (
                  <Link href="/app/usage" className="mt-1 inline-block text-[12.5px] underline underline-offset-4">
                    See your balance and usage
                  </Link>
                ) : null}
              </Alert>
            ) : null}
            <PrimaryButton type="submit" size="lg" loading={busy} disabled={broke} className="w-full">
              {busy ? 'Starting search' : 'Start search'}
            </PrimaryButton>
          </div>
        </Panel>
      </form>
    </>
  )
}

function CostLine({ label, value, muted = false }: { label: string; value: string; muted?: boolean }) {
  return (
    <div className="flex items-baseline justify-between gap-4">
      <dt className="text-text-1">{label}</dt>
      <dd className={cn('readout', muted ? 'text-text-1' : 'text-text-0')}>{value}</dd>
    </div>
  )
}
