import test from "node:test";
import assert from "node:assert/strict";
import { renderToStaticMarkup } from "react-dom/server";
import { getDevelopmentSerial, isCompleteLicenseKey } from "../src/lib/licenseKey";
import LicenseGate from "../src/components/licensing/LicenseGate";
import { useAppStore } from "../src/stores/useAppStore";
import { useLicenseStore } from "../src/stores/useLicenseStore";
import type { LicenseState } from "../src/types";

// The runner supplies an independent expected result for each compiled gate combination.
declare const EXPECTED_DEV_SERIAL: boolean;

test("only the explicitly enabled development build accepts the exact test serial", () => {
  assert.equal(getDevelopmentSerial(), EXPECTED_DEV_SERIAL ? "ELECTRO123456789" : undefined);
  assert.equal(isCompleteLicenseKey(["ELEC", "TRO1", "2345", "6789"]), EXPECTED_DEV_SERIAL);
  assert.equal(isCompleteLicenseKey(["elec", "tro1", "2345", "6789"]), EXPECTED_DEV_SERIAL);
  assert.equal(isCompleteLicenseKey(["ELEC", "TRO1", "2345", "6788"]), false);
  assert.equal(isCompleteLicenseKey(["ELEC", "TRO1", "2345", "678"]), false);
  assert.equal(isCompleteLicenseKey(["ABCD", "2345", "EFGH", "JKLM"]), true);
  assert.equal(isCompleteLicenseKey(["", "", "", ""]), false);
});

test("activation UI prefills and labels the serial only in explicitly enabled development", () => {
  const appInitial = useAppStore.getInitialState();
  const licenseInitial = useLicenseStore.getInitialState();
  const savedApp = { ...appInitial };
  const savedLicense = { ...licenseInitial };
  Object.assign(appInitial, { engineOnline: true, engineError: "" });
  Object.assign(licenseInitial, { license: null, loading: false, error: "" });
  let html: string;
  try { html = renderToStaticMarkup(<LicenseGate><span>Studio is ready</span></LicenseGate>); }
  finally { Object.assign(appInitial, savedApp); Object.assign(licenseInitial, savedLicense); }
  assert.doesNotMatch(html, /Studio is ready/);
  if (EXPECTED_DEV_SERIAL) {
    assert.match(html, /Development testing is enabled/);
    assert.match(html, /Development test serial: ELECTRO123456789/);
    for (const group of ["ELEC", "TRO1", "2345", "6789"]) assert.ok(html.includes(`value="${group}"`));
  } else {
    assert.doesNotMatch(html, /Development test serial|Development testing is enabled/);
    assert.equal((html.match(/value=""/g) || []).length, 4);
  }
});

function renderExpiredActivation(source: LicenseState["source"]): string {
  const appInitial = useAppStore.getInitialState();
  const licenseInitial = useLicenseStore.getInitialState();
  const savedApp = { ...appInitial };
  const savedLicense = { ...licenseInitial };
  const license: LicenseState = {
    valid: false, source, instance_id: "test-instance", fingerprint_id: "test-device",
    instance_name: "Development test", email: "", status: "expired", expires_at: "2026-10-06T00:00:00Z",
    needs_revalidation: true, has_activation: true, needs_verification: true,
    current_app_version: "1.0.0", last_license_verified_app_version: "1.0.0", error: "Test session expired",
  };
  Object.assign(appInitial, { engineOnline: true, engineError: "" });
  Object.assign(licenseInitial, { license, loading: false, activating: false, verifying: false, error: "" });
  try { return renderToStaticMarkup(<LicenseGate><span>Studio is ready</span></LicenseGate>); }
  finally { Object.assign(appInitial, savedApp); Object.assign(licenseInitial, savedLicense); }
}

test("expired development sessions can enter the serial again only when development testing is enabled", () => {
  const html = renderExpiredActivation("dev_test");
  assert.doesNotMatch(html, /Studio is ready/);
  if (EXPECTED_DEV_SERIAL) {
    assert.match(html, /Enter License Key/);
    assert.doesNotMatch(html, /Verify Existing License|Retry Verification/);
    for (const group of ["ELEC", "TRO1", "2345", "6789"]) assert.ok(html.includes(`value="${group}"`));
    const nextButton = html.match(/<button[^>]*>Next &gt;<\/button>/)?.[0];
    assert.ok(nextButton, "reactivation should have a Next button");
    assert.doesNotMatch(nextButton, /disabled/);
  } else {
    assert.match(html, /Verify Existing License|Retry Verification/);
    assert.doesNotMatch(html, /License key group|Next &gt;/);
  }
});

test("ordinary expired activations keep the verification flow even during development testing", () => {
  const html = renderExpiredActivation("verification_required");
  assert.match(html, /Verify Existing License/);
  assert.match(html, /Retry Verification/);
  assert.doesNotMatch(html, /Studio is ready|License key group|Next &gt;/);
});
