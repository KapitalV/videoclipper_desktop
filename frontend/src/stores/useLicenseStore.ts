import { create } from "zustand";
import type { LicenseState } from "../types";
import { licenseApi } from "../lib/api";

interface LicenseStoreState {
  license: LicenseState | null;
  loading: boolean;
  activating: boolean;
  verifying: boolean;
  error: string;
  refresh: () => Promise<void>;
  activate: (key: string) => Promise<boolean>;
  verify: () => Promise<boolean>;
  deactivate: () => Promise<void>;
  resetError: () => void;
}

let refreshInFlight: Promise<void> | null = null;
let startupChecked = false;

export const useLicenseStore = create<LicenseStoreState>((set, get) => ({
  license: null,
  loading: true,
  activating: false,
  verifying: false,
  error: "",

  refresh: async () => {
    if (get().verifying) return;
    if (refreshInFlight) return refreshInFlight;
    refreshInFlight = (async () => {
      if (!get().license) set({ loading: true });
      try {
        let license = await licenseApi.status();
        // An authentic current-version receipt can open the studio immediately
        // while its online revocation check runs. New versions remain gated.
        set({ license, loading: false, error: "" });
        // Keep the new-version page visible before its own verification starts.
        if (!startupChecked && license.has_activation && !license.needs_verification) {
          license = await licenseApi.revalidate();
          startupChecked = true;
        }
        set({ license, loading: false, error: "" });
      } catch (error) {
        set({ loading: false, error: error instanceof Error ? error.message : "Engine unreachable" });
      }
    })();
    try { await refreshInFlight; } finally { refreshInFlight = null; }
  },

  verify: async () => {
    if (refreshInFlight) await refreshInFlight;
    if (get().verifying) return false;
    set({ verifying: true, error: "" });
    try {
      const license = await licenseApi.revalidate();
      startupChecked = true;
      set({ license, verifying: false, error: license.error || "" });
      return license.valid;
    } catch (error) {
      set({ verifying: false, error: error instanceof Error ? error.message : "License verification failed" });
      return false;
    }
  },

  activate: async (key: string) => {
    set({ activating: true, error: "" });
    try {
      const license = await licenseApi.activate(key);
      startupChecked = license.valid;
      set({ license, activating: false });
      return license.valid;
    } catch (error) {
      set({
        activating: false,
        error: error instanceof Error ? error.message : "Activation failed",
      });
      return false;
    }
  },

  deactivate: async () => {
    try {
      const license = await licenseApi.deactivate();
      startupChecked = false;
      set({ license });
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "Deactivation failed" });
    }
  },

  resetError: () => set({ error: "" }),
}));
