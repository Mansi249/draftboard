/** Let the project compiler check TS bindings, including type-only imports and JSX references. */
import js from '@eslint/js'
import parser from '@babel/eslint-parser'
import hooks from 'eslint-plugin-react-hooks'
import globals from 'globals'

export default [
  { ignores: ['dist/**', 'test-results/**', 'playwright-report/**'] },
  js.configs.recommended,
  { files: ['**/*.mjs', '*.ts', 'e2e/**/*.ts'], languageOptions: { globals: globals.node } },
  { files: ['src/**/*.{ts,tsx}', 'e2e/**/*.ts'], languageOptions: { globals: globals.browser } },
  {
    files: ['**/*.{ts,tsx}'],
    languageOptions: {
      parser, parserOptions: { requireConfigFile: false, babelOptions: {
        babelrc: false, configFile: false, parserOpts: { plugins: ['typescript', 'jsx'] },
      } },
    },
    plugins: { 'react-hooks': hooks },
    rules: {
      // Core ESLint cannot distinguish type declarations from runtime bindings.
      'no-undef': 'off', 'no-unused-vars': 'off',
      'react-hooks/rules-of-hooks': 'error', 'react-hooks/exhaustive-deps': 'error',
    },
  },
]
