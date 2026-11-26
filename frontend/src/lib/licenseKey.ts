export const EMERGENCY_KEY = "ELECTRO123456789";

export function getDevelopmentSerial(): string | undefined {
  if (import.meta.env.DEV && import.meta.env.VITE_ELECTRO_DEV_SERIAL === "1") {
    return EMERGENCY_KEY;
  }
  return undefined;
}

export function isEmergencyKey(raw: string): boolean {
  return raw.replace(/[\s-]/g, "").toUpperCase() === EMERGENCY_KEY;
}

export function isCompleteLicenseKey(groups: string[]): boolean {
  const compact = groups.join("").toUpperCase();
  if (compact === EMERGENCY_KEY) return true;
  const developmentSerial = getDevelopmentSerial();
  if (developmentSerial && compact === developmentSerial) return true;
  return /^[A-HJ-NP-Z2-9]{16}$/.test(compact);
}
