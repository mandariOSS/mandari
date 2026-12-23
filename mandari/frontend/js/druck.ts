/**
 * Gedruckt wird immer hell (Issue #1967): Papier ist weiß, helle Schrift und dunkle Karten wären unlesbar.
 * Vor dem Druck verliert <html> die Klasse `dark`, danach bekommt es sie zurück; die Einstellung bleibt unberührt.
 */
export function installHellDrucken(): void {
  const { classList } = document.documentElement
  let warDunkel = false
  window.addEventListener('beforeprint', () => {
    warDunkel ||= classList.contains('dark')
    classList.remove('dark')
  })
  window.addEventListener('afterprint', () => {
    if (warDunkel) classList.add('dark')
    warDunkel = false
  })
}
