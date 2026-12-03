// Typdeklarationen für Alpine-Plugins ohne eigene Typen (ambient, daher ohne Imports)

// CSP-Build von Alpine (#172): dieselbe Schnittstelle wie alpinejs, Ausdrücke ohne eval
declare module '@alpinejs/csp' {
  const Alpine: import('alpinejs').Alpine
  export default Alpine
}

declare module '@alpinejs/collapse' {
  const collapse: import('alpinejs').PluginCallback
  export default collapse
}

declare module '@alpinejs/focus' {
  const focus: import('alpinejs').PluginCallback
  export default focus
}

// Lucide-Icons, die im Projekt vorkommen (Vite-Plugin frontend/vite/lucide-icons.ts)
declare module 'virtual:lucide-icons' {
  export const icons: import('lucide').Icons
}
