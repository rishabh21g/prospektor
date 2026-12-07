/* What is particular to Apollo on the integrations screens (docs/08-integrations/apollo.md §4, §6). Pure. */

export const APOLLO_PLANS = ['free', 'basic', 'professional', 'organization'] as const
export type ApolloPlan = (typeof APOLLO_PLANS)[number]

/* Apollo's published requests an hour for each plan: the window a send runs into first (apollo.md §6). */
const HOURLY: Record<ApolloPlan, number> = { free: 200, basic: 400, professional: 400, organization: 600 }
const NAMES: Record<ApolloPlan, string> = { free: 'Free', basic: 'Basic', professional: 'Professional', organization: 'Organization' }

/* Prospektor uses four fifths of a limit, and a hundred businesses take about two requests. */
const SHARE = 0.8
const BUSINESSES_PER_REQUEST = 50

/** The plan a connection is counted on: the one chosen, else Free, the most careful. */
export const apolloPlanOf = (connection: { settings: Record<string, unknown> }): ApolloPlan => {
  const stored = connection.settings.plan
  return APOLLO_PLANS.includes(stored as ApolloPlan) ? (stored as ApolloPlan) : 'free'
}

/** About how many businesses an hour a plan carries, for the hint under the choice. */
export const apolloHourly = (plan: ApolloPlan) => Math.floor(HOURLY[plan] * SHARE) * BUSINESSES_PER_REQUEST

export const apolloPlanOptions = () =>
  APOLLO_PLANS.map((plan) => ({
    value: plan,
    label: NAMES[plan],
    description: `About ${apolloHourly(plan).toLocaleString('en')} businesses an hour.`,
  }))

export const apolloPlanHint = (plan: ApolloPlan) =>
  `Apollo limits requests by plan. On ${NAMES[plan]}, Prospektor sends about ${apolloHourly(plan).toLocaleString('en')} businesses an hour; a larger send pauses and carries on by itself. If you are not sure, leave it on Free.`
