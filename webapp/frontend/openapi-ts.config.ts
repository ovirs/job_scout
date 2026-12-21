import { defineConfig } from '@hey-api/openapi-ts'

// Generates the API client in src/api from the backend's OpenAPI schema.
// Run `npm run generate-api` after changing the backend's HTTP API.
//
// openapi-ts needs TypeScript's old JavaScript API, which TypeScript 7 removed. So in
// package.json `typescript` is an alias for TypeScript 6, and `@typescript/native` provides
// the TypeScript 7 `tsc` that checks the app.
export default defineConfig({
  input: 'openapi.json',
  output: 'src/api',
  // The API is served from the same origin, under /api
  plugins: [{ name: '@hey-api/client-fetch', baseUrl: false }, '@tanstack/react-query'],
})
