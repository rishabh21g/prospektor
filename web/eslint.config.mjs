import { defineConfig, globalIgnores } from 'eslint/config'
import nextVitals from 'eslint-config-next/core-web-vitals'
import nextTypescript from 'eslint-config-next/typescript'

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTypescript,
  globalIgnores(['.next/**', 'out/**', 'next-env.d.ts', 'lib/types/openapi.d.ts']),
  // Registry components are kept as the registry wrote them (CLAUDE.md), so what the React Compiler
  // would have them rewrite is reported, not enforced.
  {
    files: ['components/ui/**', 'components/wensity/**', 'components/osui/**', 'components/reui/**', 'components/vengeance/**'],
    rules: { 'react-hooks/preserve-manual-memoization': 'warn', 'react-hooks/refs': 'warn' },
  },
])

export default eslintConfig
