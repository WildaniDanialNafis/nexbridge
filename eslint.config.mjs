import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  // Override default ignores of eslint-config-next.
  globalIgnores([
    // Default ignores of eslint-config-next:
    ".next/**",
    "out/**",
    "build/**",
    "next-env.d.ts",
    "open-next.config.ts",

    // Generated Cloudflare/OpenNext output is not application source.
    // It is recreated by the build and must not be linted as authored code.
    ".open-next/**",
    "**/.open-next/**",
    ".wrangler/**",
    "**/.wrangler/**",
  ]),
]);

export default eslintConfig;
