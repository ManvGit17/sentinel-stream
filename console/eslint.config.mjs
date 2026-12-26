import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTypescript from "eslint-config-next/typescript";

export default defineConfig([
    ...nextVitals,
    ...nextTypescript,
    // Reports and answers can carry text an attacker wrote into a log: no raw HTML, ever.
    { rules: { "react/no-danger": "error" } },
    globalIgnores([".next/**", "next-env.d.ts", "test-results/**", "playwright-report/**"]),
]);
