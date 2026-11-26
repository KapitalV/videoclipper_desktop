import { useEffect, useRef, useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { invoke } from "@tauri-apps/api/core";
import type { ClipboardEvent, KeyboardEvent, ReactNode } from "react";

import { useAppStore } from "../../stores/useAppStore";
import { useLicenseStore } from "../../stores/useLicenseStore";
import { getDevelopmentSerial, isCompleteLicenseKey } from "../../lib/licenseKey";
import BrandLogo from "../BrandLogo";

const EMPTY_GROUPS = ["", "", "", ""];

const safeWindowAction = (action: "minimize" | "maximize" | "close") => {
  try {
    const currentWindow = getCurrentWindow();
    if (action === "minimize") void currentWindow.minimize();
    if (action === "maximize") void currentWindow.toggleMaximize();
    if (action === "close") void currentWindow.close();
  } catch {
    /* Browser preview: native window controls are unavailable. */
  }
};

function compactId(value: string | undefined, size = 12): string {
  if (!value) return "Waiting...";
  return value.length > size ? `${value.slice(0, size)}...` : value;
}

/** Blocks the product UI until a server-validated activation has been stored. */
export default function LicenseGate({ children }: { children: ReactNode }) {
  const developmentSerial = import.meta.env.DEV ? getDevelopmentSerial() : undefined;
  const license = useLicenseStore((state) => state.license);
  const loading = useLicenseStore((state) => state.loading);
  const activating = useLicenseStore((state) => state.activating);
  const verifying = useLicenseStore((state) => state.verifying);
  const error = useLicenseStore((state) => state.error);
  const refresh = useLicenseStore((state) => state.refresh);
  const activate = useLicenseStore((state) => state.activate);
  const verify = useLicenseStore((state) => state.verify);
  const resetError = useLicenseStore((state) => state.resetError);
  const engineOnline = useAppStore((state) => state.engineOnline);
  const engineError = useAppStore((state) => state.engineError);
  const setEngineError = useAppStore((state) => state.setEngineError);
  const [restartingEngine, setRestartingEngine] = useState(false);
  const [groups, setGroups] = useState<string[]>(() => developmentSerial
    ? [0, 1, 2, 3].map((index) => developmentSerial.slice(index * 4, index * 4 + 4))
    : [...EMPTY_GROUPS]);
  const inputs = useRef<Array<HTMLInputElement | null>>([]);
  const attemptedVersion = useRef("");
  const licenseServiceReady = Boolean(license) || engineOnline;
  const developmentTestActivation = Boolean(developmentSerial && license?.source === "dev_test");
  const verificationPage = Boolean(license?.has_activation && !license.valid && !developmentTestActivation);

  useEffect(() => {
    void refresh();
    const timer = setInterval(() => {
      if (!useLicenseStore.getState().verifying) void refresh();
    }, 30000);
    return () => clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    if (developmentTestActivation) return;
    if (!engineOnline || !license?.needs_verification || !license.has_activation) return;
    const version = license.current_app_version;
    if (attemptedVersion.current === version) return;
    // Allow the verification page to paint before starting the request.
    const frame = requestAnimationFrame(() => { attemptedVersion.current = version; void verify(); });
    return () => cancelAnimationFrame(frame);
  }, [developmentTestActivation, engineOnline, license?.needs_verification, license?.has_activation, license?.current_app_version, verify]);

  const restartEngine = async () => {
    setRestartingEngine(true);
    setEngineError("");
    try { await invoke("restart_engine"); await refresh(); }
    catch (cause) { setEngineError(cause instanceof Error ? cause.message : String(cause)); }
    finally { setRestartingEngine(false); }
  };

  if (!engineOnline || (loading && !license)) return (
    <div className="license-desktop">
      <section className="classic-window" aria-labelledby="engine-start-title">
        <header className="classic-titlebar" data-tauri-drag-region>
          <div className="classic-title" data-tauri-drag-region><BrandLogo className="classic-title-icon" /><span>ElectroShorts</span></div>
          <div className="classic-window-controls"><button type="button" aria-label="Close" onClick={() => safeWindowAction("close")}>×</button></div>
        </header>
        <div className="classic-body">
          <h1 id="engine-start-title">{engineOnline ? "Checking activation" : engineError ? "Engine could not start" : "Starting ElectroShorts"}</h1>
          <p className="classic-subtitle" role="status">{engineOnline ? "Checking this computer for an existing activation..." : engineError || "Waiting for the local engine health check..."}</p>
          {!engineOnline && engineError && <button type="button" className="classic-button classic-primary-button" disabled={restartingEngine} onClick={() => void restartEngine()}>{restartingEngine ? "Starting..." : "Retry Engine"}</button>}
        </div>
      </section>
    </div>
  );

  if (license?.valid) return <>
    {developmentSerial && license.source === "dev_test" && <div role="status" className="fixed bottom-2 right-2 z-50 rounded border border-amber-400 bg-amber-100 px-3 py-2 text-xs text-amber-950">
      Development test activation · resets when the dev server stops
    </div>}
    {children}
  </>;

  const licenseKey = groups.join("-");
  const keyComplete = isCompleteLicenseKey(groups);

  const updateGroup = (index: number, rawValue: string) => {
    const value = rawValue.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 4);
    setGroups((current) => current.map((group, groupIndex) => (groupIndex === index ? value : group)));
    resetError();
    if (value.length === 4 && index < inputs.current.length - 1) inputs.current[index + 1]?.focus();
  };

  const handlePaste = (event: ClipboardEvent<HTMLInputElement>) => {
    const value = event.clipboardData.getData("text").toUpperCase().replace(/[^A-Z0-9]/g, "");
    if (value.length < 8) return;
    event.preventDefault();
    setGroups([0, 1, 2, 3].map((index) => value.slice(index * 4, index * 4 + 4)));
    resetError();
    inputs.current[3]?.focus();
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLInputElement>, index: number) => {
    if (event.key === "Backspace" && !groups[index] && index > 0) inputs.current[index - 1]?.focus();
    if (event.key === "Enter" && keyComplete && licenseServiceReady && !activating) void handleActivate();
  };

  const handleActivate = async () => {
    if (!keyComplete || activating) return;
    if (!licenseServiceReady) {
      await refresh();
      if (!useLicenseStore.getState().license) return;
    }
    await activate(licenseKey);
  };

  const clearKey = () => {
    setGroups(EMPTY_GROUPS);
    resetError();
    inputs.current[0]?.focus();
  };

  const serviceMessage = !licenseServiceReady
    ? "Starting the local licensing service..."
    : loading
      ? "Checking this computer for an existing activation..."
      : developmentSerial
        ? `Development test serial: ${developmentSerial}.`
        : "Enter your license key or emergency serial (ELECTRO123456789).";

  return (
    <div className="license-desktop">
      <section className="classic-window" aria-labelledby="activation-title">
        <header className="classic-titlebar" data-tauri-drag-region>
          <div className="classic-title" data-tauri-drag-region>
            <BrandLogo className="classic-title-icon" />
            <span data-tauri-drag-region>{verificationPage ? "License Verification" : "Software Activation"}</span>
          </div>
          <div className="classic-window-controls">
            <button type="button" aria-label="Minimize" onClick={() => safeWindowAction("minimize")}>_</button>
            <button type="button" aria-label="Maximize" onClick={() => safeWindowAction("maximize")}>□</button>
            <button type="button" aria-label="Close" onClick={() => safeWindowAction("close")}>×</button>
          </div>
        </header>

        <div className="classic-body">
          <div className="classic-heading-row">
            <div>
              <p className="classic-kicker">ElectroShorts Setup</p>
              <h1 id="activation-title">{verificationPage ? "Verify Existing License" : "Enter License Key"}</h1>
              <p className="classic-subtitle">{verificationPage
                ? `Checking your existing activation for ElectroShorts ${license?.current_app_version}.`
                : developmentSerial
                  ? "Development testing is enabled. Activate the test serial to open the studio."
                  : "Activate this copy before opening the studio."}</p>
            </div>
            <BrandLogo className="classic-product-logo" alt="" />
          </div>

          {verificationPage ? (
            <p className="classic-subtitle" role="status">
              {verifying ? "Verifying your existing license..." : "Your existing activation is preserved. Connect to the internet and retry verification."}
              {" "}You do not need to enter your key again.
            </p>
          ) : <>
          <label className="classic-label" htmlFor="license-group-0">License Key</label>
          <div className="classic-license-inputs" onPaste={handlePaste}>
            {groups.map((group, index) => (
              <div className="classic-license-group" key={index}>
                {index > 0 && <span aria-hidden="true">-</span>}
                <input
                  id={`license-group-${index}`}
                  ref={(node) => { inputs.current[index] = node; }}
                  value={group}
                  maxLength={4}
                  inputMode="text"
                  autoCapitalize="characters"
                  autoComplete="off"
                  spellCheck={false}
                  aria-label={`License key group ${index + 1}`}
                  onChange={(event) => updateGroup(index, event.target.value)}
                  onKeyDown={(event) => handleKeyDown(event, index)}
                />
              </div>
            ))}
          </div>
          </>}

          <fieldset className="classic-device-box">
            <legend>Device registration</legend>
            <div>
              <span>Fingerprint:</span>
              <code title={license?.fingerprint_id}>{compactId(license?.fingerprint_id, 18)}</code>
            </div>
            <div>
              <span>Instance:</span>
              <code title={license?.instance_name}>{license?.instance_name || "Preparing instance..."}</code>
            </div>
            <p>{verificationPage ? (verifying ? "Contacting the license service..." : "Waiting for license verification.") : serviceMessage}</p>
          </fieldset>

          {(error || license?.error) && (
            <div className="classic-error" role="alert">{error || license?.error}</div>
          )}

          <footer className="classic-actions">
            <span className={`classic-status-light ${licenseServiceReady ? "online" : ""}`} aria-hidden="true" />
            <span className="classic-status-copy">{licenseServiceReady ? "Engine ready" : "Engine loading"}</span>
            <div className="classic-action-buttons">
              {verificationPage ? (
                <button type="button" className="classic-button classic-primary-button" disabled={!licenseServiceReady || verifying} onClick={() => void verify()}>
                  {verifying ? "Verifying..." : "Retry Verification"}
                </button>
              ) : <><button
                type="button"
                className="classic-button classic-buy-button"
                onClick={() => window.open("https://electroshorts.com/buy", "_blank", "noopener,noreferrer")}
              >
                Buy Now
              </button>
              <button type="button" className="classic-button" onClick={clearKey}>Clear</button>
              <button
                type="button"
                className="classic-button classic-primary-button"
                disabled={!keyComplete || !licenseServiceReady || activating}
                onClick={() => void handleActivate()}
              >
                {activating ? "Activating..." : "Next >"}
              </button>
              </>}
            </div>
          </footer>
        </div>
      </section>
      <p className="classic-footer-note">ElectroShorts · License protected</p>
    </div>
  );
}
