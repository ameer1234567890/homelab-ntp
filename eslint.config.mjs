// ESLint for the dashboard's script. No plugins or imports, so `npx eslint` works without a package.json.
const browser = 'window document localStorage sessionStorage matchMedia location navigator fetch setTimeout clearTimeout setInterval clearInterval requestAnimationFrame getComputedStyle devicePixelRatio addEventListener confirm alert prompt CSS Intl AbortController ResizeObserver console';

export default [{
  files: ['static/**/*.js'],
  languageOptions: { ecmaVersion: 2022, sourceType: 'script', globals: Object.fromEntries(browser.split(' ').map(n => [n, 'readonly'])) },
  // mistakes only, no style rules
  rules: Object.fromEntries([
    'no-undef', 'no-redeclare', 'no-const-assign', 'no-dupe-args', 'no-dupe-keys', 'no-dupe-else-if', 'no-duplicate-case',
    'no-func-assign', 'no-self-assign', 'no-self-compare', 'no-unreachable', 'no-unsafe-negation', 'use-isnan', 'valid-typeof',
  ].map(r => [r, 'error']).concat([['no-unused-vars', ['error', { args: 'none', caughtErrors: 'none' }]]])),
}];
