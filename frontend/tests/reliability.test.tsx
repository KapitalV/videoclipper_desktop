import test from "node:test";
import assert from "node:assert/strict";
import { setImmediate } from "node:timers/promises";
import { renderToStaticMarkup } from "react-dom/server";
import { clearBackendCache, getBackendBase, healthApi, clipStreamUrl, clipDownloadUrl, sanitizeClipFilename, subscribeJob } from "../src/lib/api";
import { useAppStore } from "../src/stores/useAppStore";
import ProcessingTimeline from "../src/components/clipper/ProcessingTimeline";
import LiveAnalysis from "../src/components/clipper/LiveAnalysis";
import ClipCard from "../src/components/clipper/ClipCard";
import HistoryView from "../src/components/history/HistoryView";
import SettingsModal from "../src/components/settings/SettingsModal";
import type { Clip, JobEvent, Project } from "../src/types";
import { isCompleteLicenseKey } from "../src/lib/licenseKey";
import LicenseGate from "../src/components/licensing/LicenseGate";
import { useLicenseStore } from "../src/stores/useLicenseStore";
import type { LicenseState } from "../src/types";

test('activation rejects the public shared key and accepts ordinary random keys', () => {
  assert.equal(isCompleteLicenseKey(['ELEC', 'TRO1', '2345', '678']), false);
  assert.equal(isCompleteLicenseKey(['ELEC', 'TRO1', '2345', '6789']), false);
  assert.equal(isCompleteLicenseKey(['ELEC', 'TRO1', '2345', '679']), false);
  assert.equal(isCompleteLicenseKey(['ABCD', '2345', 'EFGH', 'JKLM']), true);
  assert.equal(isCompleteLicenseKey(['', '', '', '']), false);
});

test("desktop startup does not cache port zero and authenticates fetch and media", async (t) => {
  const globals = globalThis as any;
  const originalWindow = globals.window;
  const originalTauri = globals.isTauri;
  const originalFetch = globals.fetch;
  let ready = false;
  let calls = 0;
  globals.isTauri = true;
  globals.window = { __TAURI_INTERNALS__: { invoke: async (command: string) => {
    assert.equal(command, "get_backend_connection");
    calls++;
    return { port: ready ? 18123 : 0, token: ready ? "launch-capability" : "", ready, error: "" };
  } } };
  globals.fetch = async (_url: string, init: RequestInit) => {
    assert.equal(new Headers(init.headers).get("X-Electro-Token"), "launch-capability");
    return new Response(JSON.stringify({ status: "ok" }), { status: 200 });
  };
  t.after(() => { globals.window = originalWindow; globals.isTauri = originalTauri; globals.fetch = originalFetch; clearBackendCache(); });
  clearBackendCache();
  await assert.rejects(getBackendBase(), /starting/);
  ready = true;
  assert.equal(await getBackendBase(), "http://127.0.0.1:18123");
  await healthApi.check();
  const media = new URL(await clipStreamUrl("clip-one"));
  assert.equal(media.searchParams.get("session"), "launch-capability");
  assert.equal(calls, 2);
});

function renderLicenseGate(license: LicenseState | null) {
  const appInitial = useAppStore.getInitialState();
  const licenseInitial = useLicenseStore.getInitialState();
  const savedApp = { ...appInitial };
  const savedLicense = { ...licenseInitial };
  Object.assign(appInitial, { engineOnline: true, engineError: "" });
  Object.assign(licenseInitial, { license, loading: false, error: "" });
  try { return renderToStaticMarkup(<LicenseGate><span>Studio is ready</span></LicenseGate>); }
  finally { Object.assign(appInitial, savedApp); Object.assign(licenseInitial, savedLicense); }
}

test("post-update gate displays verification without requesting the existing key", () => {
  const license: LicenseState = { valid: false, source: "verification_required", instance_id: "instance", fingerprint_id: "device",
    instance_name: "ElectroShorts-device", email: "", status: "active", expires_at: "", error: "", needs_revalidation: true,
    has_activation: true, needs_verification: true, current_app_version: "1.0.1", last_license_verified_app_version: "1.0.0" };
  const verification = renderLicenseGate(license);
  assert.match(verification, /License Verification/);
  assert.match(verification, /1\.0\.1/);
  assert.doesNotMatch(verification, /License key group/);
  assert.doesNotMatch(verification, /Studio is ready/);
  const verified = renderLicenseGate({ ...license, valid: true, source: "cache", needs_revalidation: false,
    needs_verification: false, last_license_verified_app_version: "1.0.1" });
  assert.match(verified, /Studio is ready/);
  assert.doesNotMatch(verified, /License Verification/);
});

test("missing activation renders the key entry page", () => {
  const activation = renderLicenseGate(null);
  assert.match(activation, /Software Activation/);
  assert.match(activation, /License key group 1/);
  assert.doesNotMatch(activation, /Studio is ready/);
});

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: ((event: { data: string; lastEventId: string }) => void) | null = null;
  closed = false;
  constructor(public url: string) { FakeEventSource.instances.push(this); }
  close() { this.closed = true; }
  emit(event: JobEvent, id: number) {
    this.onmessage?.({ data: JSON.stringify({ ...event, event_id: id }), lastEventId: String(id) });
  }
}

test("plain browser development routes health, media and SSE through its network origin", async (t) => {
  const globals = globalThis as any;
  const originalWindow = globals.window;
  const originalTauri = globals.isTauri;
  const originalFetch = globals.fetch;
  const originalEventSource = globals.EventSource;
  const origin = "http://192.168.1.10:5174";
  let subscription: { close: () => void } | null = null;
  globals.isTauri = false;
  globals.window = { location: new URL(origin) };
  FakeEventSource.instances = [];
  globals.EventSource = FakeEventSource;
  globals.fetch = async (url: string, init: RequestInit) => {
    assert.equal(url, `${origin}/api/health`);
    assert.equal(new Headers(init.headers).get("X-Electro-Token"), null);
    return new Response(JSON.stringify({ status: "ok" }), { status: 200 });
  };
  t.after(() => {
    subscription?.close();
    globals.window = originalWindow;
    globals.isTauri = originalTauri;
    globals.fetch = originalFetch;
    globals.EventSource = originalEventSource;
    FakeEventSource.instances = [];
    clearBackendCache();
  });
  clearBackendCache();
  assert.equal(await getBackendBase(), origin);
  assert.equal((await healthApi.check()).status, "ok");
  const media = new URL(await clipStreamUrl("clip /one"));
  assert.equal(media.origin, origin);
  assert.equal(media.pathname, "/api/clips/clip%20%2Fone/stream");
  assert.equal(media.searchParams.get("session"), "");
  subscription = subscribeJob("network-job", () => {});
  await setImmediate();
  assert.equal(FakeEventSource.instances.length, 1);
  const events = new URL(FakeEventSource.instances[0].url);
  assert.equal(events.origin, origin);
  assert.equal(events.pathname, "/api/jobs/network-job/events");
  assert.equal(events.searchParams.get("after_event_id"), "0");
  assert.equal(events.searchParams.get("session"), "");
});

async function setup(t: any) {
  useAppStore.getState().resetJobs();
  useAppStore.setState({ currentProjectId: "project-1", clips: [], currentSource: null });
  FakeEventSource.instances = [];
  t.mock.method(globalThis, "setTimeout", () => 1);
  t.mock.method(globalThis, "clearTimeout", () => {});
  const original = globalThis.EventSource;
  globalThis.EventSource = FakeEventSource as any;
  t.after(() => {
    useAppStore.getState().resetJobs();
    globalThis.EventSource = original;
  });
  clearBackendCache();
  await getBackendBase();
}

function clip(id: string, status: Clip["status"]): Clip {
  return { id, project_id: "project-1", title: id, status, start_time: 0, end_time: 20,
    hook_score: 80, rationale: "Test", detection_provider: "Local Heuristic", layout_type: "solo",
    output_format: "9:16", video_path: status === "ready" ? "output.mp4" : "", thumb_path: "",
    subtitle_path: "", error: status === "error" ? "Injected render failure" : "", created_at: "" };
}

function renderCurrentState(element: React.ReactElement) {
  // Zustand SSR reads its initial snapshot. Supply the tested client state for
  // this render only; production components and selectors remain unchanged.
  const initial = useAppStore.getInitialState();
  const saved = { ...initial };
  Object.assign(initial, useAppStore.getState());
  try {
    return renderToStaticMarkup(element);
  } finally {
    Object.assign(initial, saved);
  }
}

test("SSE reconnect resumes at last processed ID, ignores duplicates, and stops after terminal", async (t) => {
  await setup(t);
  const events: JobEvent[] = [];
  const subscription = subscribeJob("job-1", event => events.push(event));
  await setImmediate();
  const first = FakeEventSource.instances[0];
  assert.equal(new URL(first.url).searchParams.get("after_event_id"), "0");
  first.emit({ type: "clip", clip: clip("ready", "ready") }, 3);
  first.onerror?.();
  assert.equal(first.closed, true);
  const retry = (globalThis.setTimeout as any).mock.calls.at(-1).arguments[0];
  retry();
  await setImmediate();
  const second = FakeEventSource.instances[1];
  assert.equal(new URL(second.url).searchParams.get("after_event_id"), "3");
  second.emit({ type: "clip", clip: clip("ready", "queued") }, 2);
  second.emit({ type: "clip", clip: clip("ready", "ready") }, 3);
  second.emit({ type: "clip", clip: clip("failed", "error") }, 4);
  second.emit({ type: "done", ready_clips: 1, failed_clips: 1, total_clips: 2 }, 5);
  assert.deepEqual(events.map(e => e.event_id), [3, 4, 5]);
  assert.equal(second.closed, true);
  const timerCount = (globalThis.setTimeout as any).mock.callCount();
  second.onerror?.();
  assert.equal((globalThis.setTimeout as any).mock.callCount(), timerCount);
  subscription.close();
});

test("store recovers missed ready/failed clips and displays partial completion without spinners", async (t) => {
  await setup(t);
  useAppStore.getState().watchJob("partial", "pipeline", "project-1");
  await setImmediate();
  const source = FakeEventSource.instances[0];
  source.emit({ type: "stage", stage: "tracking", status: "running", progress: 0.8 }, 1);
  source.emit({ type: "stage", stage: "render", status: "running", progress: 0.7 }, 2);
  assert.equal(useAppStore.getState().activeJobs.partial.overall, 0.8);
  source.emit({ type: "clip", clip: clip("a", "queued") }, 3);
  source.emit({ type: "clip", clip: clip("b", "queued") }, 4);
  source.onerror?.();
  (globalThis.setTimeout as any).mock.calls.at(-1).arguments[0]();
  await setImmediate();
  const reconnected = FakeEventSource.instances[1];
  reconnected.emit({ type: "clip", clip: clip("a", "ready"), ready_clips: 1 }, 5);
  reconnected.emit({ type: "clip", clip: clip("b", "error"), failed_clips: 1 }, 6);
  reconnected.emit({ type: "done", ready_clips: 1, failed_clips: 1, total_clips: 2, priority_complete: false }, 7);
  const state = useAppStore.getState();
  assert.deepEqual(state.clips.map(c => c.status), ["ready", "error"]);
  assert.equal(state.activeJobs.partial.failedClips, 1);
  assert.equal(state.activeJobs.partial.overall, 1);
  assert.ok(Object.values(state.activeJobs.partial.stages).every(stage => stage?.status !== "running"));
  const timeline = renderCurrentState(<ProcessingTimeline jobId="partial" />);
  assert.match(timeline, /Completed with failures/);
  assert.match(timeline, /1 failed/);
  assert.match(timeline, /Priority target not reached/);
  assert.doesNotMatch(timeline, /Rendering priority clips|animate-spin/);
  assert.match(renderCurrentState(<LiveAnalysis jobId="partial" />), /Partial completion/);
});

test("all-failed terminal state shows stopped processing and preserves failure counts", async (t) => {
  await setup(t);
  useAppStore.getState().watchJob("failed", "pipeline", "project-1");
  await setImmediate();
  const source = FakeEventSource.instances[0];
  source.emit({ type: "stage", stage: "render", status: "running", progress: 0.9 }, 1);
  source.emit({ type: "error", message: "All clips failed", ready_clips: 0, failed_clips: 2, total_clips: 2 }, 2);
  const html = renderCurrentState(<LiveAnalysis jobId="failed" />);
  assert.match(html, /Processing stopped/);
  assert.match(html, /2 failed/);
  assert.doesNotMatch(html, /Your completed shorts are ready|animate-spin/);
});

test("background project events cannot contaminate the open project's clip list", async (t) => {
  await setup(t);
  useAppStore.getState().watchJob("background", "pipeline", "project-2");
  await setImmediate();
  FakeEventSource.instances[0].emit({ type: "clip", clip: { ...clip("other", "ready"), project_id: "project-2" } }, 1);
  assert.deepEqual(useAppStore.getState().clips, []);
});

test("a new rerender can report failure on a previously ready clip", async (t) => {
  await setup(t);
  useAppStore.getState().setClips([clip("existing", "ready")]);
  useAppStore.getState().watchJob("rerender", "render", "project-1");
  await setImmediate();
  FakeEventSource.instances[0].emit({ type: "clip", clip: clip("existing", "error") }, 1);
  assert.equal(useAppStore.getState().clips[0].status, "error");
  assert.equal(useAppStore.getState().clips[0].error, "Injected render failure");
});

test("sanitizeClipFilename and clipDownloadUrl produce safe title downloads", async (t) => {
  const globals = globalThis as any;
  const originalWindow = globals.window;
  const originalTauri = globals.isTauri;
  globals.isTauri = false;
  globals.window = { location: new URL("http://localhost:5174") };
  t.after(() => {
    globals.window = originalWindow;
    globals.isTauri = originalTauri;
    clearBackendCache();
  });
  clearBackendCache();

  assert.equal(sanitizeClipFilename('01 · Wild: <GTA 6>? /Chaos* | "Test"'), "01 · Wild GTA 6 Chaos Test.mp4");
  assert.equal(sanitizeClipFilename("CON"), "CON_clip.mp4");
  const dl = new URL(await clipDownloadUrl("clip-123"));
  assert.equal(dl.pathname, "/api/clips/clip-123/download");
});

test("SettingsModal output location, ClipCard Save, and History Content view render cleanly", () => {
  const settingsHtml = renderCurrentState(<SettingsModal open={true} onClose={() => {}} />);
  assert.match(settingsHtml, /Saved shorts location/);
  assert.match(settingsHtml, /Browse/);
  assert.match(settingsHtml, /Default/);

  const sampleClip: Clip = {
    ...clip("01 · My Viral Hook", "ready"),
    video_path: "C:\\Shorts\\01 · My Viral Hook.mp4",
    seo_title: "My Viral Hook Explained Fast",
    seo_description: "Full breakdown of the viral hook.\n\n#Viral #Shorts",
  };
  const readyClipHtml = renderCurrentState(
    <ClipCard clip={sampleClip} onOpen={() => {}} onPublish={() => {}} />,
  );
  assert.match(readyClipHtml, /Save short to any location/);

  const sampleProject: Project = {
    id: "project-1",
    title: "GTA 6 Breakdown",
    source_type: "url",
    source_value: "https://youtu.be/example",
    status: "ready",
    duration: 600,
    output_format: "9:16",
    output_width: 1080,
    output_height: 1920,
    processing_seconds: 120,
    processing_started_at: null,
    completed_at: null,
    total_clips: 1,
    ready_clips: 1,
    failed_clips: 0,
    language: "en",
    error: "",
    created_at: "2026-12-03T12:00:00Z",
  };
  const historyHtml = renderCurrentState(
    <HistoryView
      onOpenClip={() => {}}
      onPublishClip={() => {}}
      initialProjects={[sampleProject]}
      initialClipsByProject={{ "project-1": [sampleClip] }}
      initialExpandedProjectId="project-1"
    />,
  );
  assert.match(historyHtml, /Content view/);
  assert.match(historyHtml, /Output clips SEO content \(1\)/);
  assert.match(historyHtml, /01 · My Viral Hook\.mp4/);
  assert.match(historyHtml, /My Viral Hook Explained Fast/);
  assert.match(historyHtml, /Full breakdown of the viral hook\./);
  assert.match(historyHtml, /Save As/);
  assert.match(historyHtml, /Refresh SEO/);
});
