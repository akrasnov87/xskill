/* Конфигурация сборки Tailwind (используется только на этапе сборки, в рантайме не загружается). См. BUILD.md в том же каталоге. */
module.exports = {
  content: ['./index.html', './app.js'],
  darkMode: 'selector',
  theme: { extend: {} },
  corePlugins: { preflight: true },
};
