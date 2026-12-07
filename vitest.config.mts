import { existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  resolve: { alias: { '@': fileURLToPath(new URL('./', import.meta.url)) } },
  test: {
    include: ['lib/**/*.test.ts', 'components/**/*.test.ts'],
    // the Expo app's tsconfig extends a package installed only inside mobile/ (not in the web app's CI)
    exclude: existsSync(new URL('./mobile/node_modules/expo', import.meta.url)) ? [] : ['lib/mobile-address.test.ts'],
    environment: 'node',
  },
})
