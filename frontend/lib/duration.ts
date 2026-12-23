// Preserve decimal minutes in the API. Round once so 59.99 seconds carries.
export function duration(minutes: number | null | undefined, signed = false): string {
  if (minutes == null || !Number.isFinite(minutes)) return "—";
  const sign = minutes < 0 ? "−" : signed && minutes > 0 ? "+" : "";
  const seconds = Math.round(Math.abs(minutes) * 60);
  if (minutes !== 0 && seconds === 0) return sign + "<1s";
  const whole = Math.floor(seconds / 60);
  return sign + (whole ? whole + "m " + String(seconds % 60).padStart(2,"0") : String(seconds)) + "s";
}
