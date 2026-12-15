import eslint from '@eslint/js'
import tseslint from 'typescript-eslint'

export default tseslint.config(
  { ignores: ['frames/', 'node_modules/', '.claude-plugin/types/', '.crew/', '.venv/', 'cwcrew/', 'eslint.config.js'] },
  eslint.configs.recommended,
  tseslint.configs.strictTypeChecked,
  tseslint.configs.stylisticTypeChecked,
  {
    languageOptions: { parserOptions: { projectService: true, tsconfigRootDir: import.meta.dirname } },
    rules: {
      // Numbers in templates are the common case in the text layout; only non-primitives are a bug.
      '@typescript-eslint/restrict-template-expressions': ['error', { allowNumber: true }],
      // `||` is deliberate on log fields: '' and 0 count as missing there, `??` would change behavior.
      '@typescript-eslint/prefer-nullish-coalescing': 'off',
      // Strings are spread into code points on purpose (grid cells, glyph rows); the rule's array-of-chars worry does not apply.
      '@typescript-eslint/no-misused-spread': 'off',
    },
  },
  {
    files: ['tests/board-reply.mjs'],
    ...tseslint.configs.disableTypeChecked,
  },
  {
    files: ['tests/**'],
    rules: {
      // Engine handlers (on(...), test bodies) must return a Promise even when the body is synchronous.
      '@typescript-eslint/require-await': 'off',
      // The `as never` casts on fake engine replies are required by tsc (43 errors without them); the rule disagrees with the compiler.
      '@typescript-eslint/no-unnecessary-type-assertion': 'off',
      // Fixture lookups under noUncheckedIndexedAccess; a missing entry should fail the test loudly.
      '@typescript-eslint/no-non-null-assertion': 'off',
    },
  },
)
