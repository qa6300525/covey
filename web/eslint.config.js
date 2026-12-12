const tseslint = require('typescript-eslint');
const { eslintPresetsOfSimple } = require('@lark-apaas/fullstack-presets');
const { GUARDED_VIEW_FILES, coveyViewPlugin } = require('./scripts/eslint-view-selectors.cjs');

module.exports = tseslint.config(
  {
    ignores: [
      'dist',
      'dist-selfhost',
      'dist-server',
      'node_modules',
      'source_package',
      'coverage/**',
      'logs/**',
      'tmp/**',
      'temp/**',
      '.playwright-cli/**',
      '.agent/**',
      'client/src/api/gen',
      '**/*.d.ts',
      '**/*.js.map',
    ],
  },
  // Client configuration
  {
    files: ['client/**/*.{ts,tsx}', 'shared/**/*.{ts,tsx}'],
    extends: [
      ...eslintPresetsOfSimple.client,
    ],
    languageOptions: {
      parserOptions: {
        project: './tsconfig.app.json',
      },
    },
    settings: {
      'import/resolver': {
        alias: {
          map: [
            ['@', './client/src'],
            ['@client', './client'],
            ['@shared', './shared'],
          ],
          extensions: ['.js', '.jsx', '.ts', '.tsx'],
        },
      },
    },
  },
  // 视图层防绕过统一选择器守卫
  {
    files: GUARDED_VIEW_FILES,
    plugins: {
      'covey-view': coveyViewPlugin,
    },
    rules: {
      'covey-view/no-raw-view-state': 'error',
    },
  },
  // Server configuration
  {
    files: ['server/**/*.{ts,tsx}', 'shared/**/*.{ts,tsx}'],
    extends: [
      ...eslintPresetsOfSimple.server,
    ],
    languageOptions: {
      parserOptions: {
        project: './tsconfig.node.json',
      }
    },
    settings: {
      'import/resolver': {
        alias: {
          map: [['@server', './server'], ['@shared', './shared']],
          extensions: ['.js', '.jsx', '.ts', '.tsx'],
        },
      }
    }
  },
);
