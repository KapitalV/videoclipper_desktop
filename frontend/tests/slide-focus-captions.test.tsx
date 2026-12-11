import test from "node:test";
import assert from "node:assert/strict";
import type React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import VideoPicker from "../src/components/clipper/VideoPicker";
import ClipCard from "../src/components/clipper/ClipCard";
import {
  DemoStudioPanel,
  groupWordsIntoLines,
  reconcileEditedLineWords,
} from "../src/components/clipper/DemoStudioPanel";
import { useAppStore } from "../src/stores/useAppStore";
import {
  DEFAULT_CAPTION_CONFIG,
  DEFAULT_CROP_CONFIG,
  type Clip,
} from "../src/types";

test("reconcileEditedLineWords redistributes word timings smoothly when tokens change", () => {
  const original = [
    { word: "insane", start: 1.0, end: 1.4, probability: 1 },
    { word: "clutch", start: 1.4, end: 1.9, probability: 1 },
    { word: "play", start: 1.9, end: 2.2, probability: 1 },
  ];

  // Exact word count edit preserves exact timestamps
  const sameCount = reconcileEditedLineWords(original, "EPIC CLUTCH WIN");
  assert.deepEqual(
    sameCount.map((w) => [w.word, w.start, w.end]),
    [
      ["EPIC", 1.0, 1.4],
      ["CLUTCH", 1.4, 1.9],
      ["WIN", 1.9, 2.2],
    ],
  );

  // Changed word count redistributes smoothly across [1.0, 2.2]
  const changedCount = reconcileEditedLineWords(original, "WHAT A PLAY");
  assert.equal(changedCount.length, 3);
  const fourWords = reconcileEditedLineWords(original, "OH MY INSANE CLUTCH");
  assert.equal(fourWords.length, 4);
  assert.equal(fourWords[0].start, 1.0);
  assert.equal(fourWords[3].end, 2.2);

  const grouped = groupWordsIntoLines(fourWords, 2);
  assert.equal(grouped.length, 2);
});

test("VideoPicker renders Advanced Option above terms and reveals framing modes", () => {
  const renderWithStore = (element: React.ReactElement) => {
    const initial = useAppStore.getInitialState();
    const saved = { ...initial };
    Object.assign(initial, useAppStore.getState());
    try {
      return renderToStaticMarkup(element);
    } finally {
      Object.assign(initial, saved);
    }
  };

  useAppStore.setState({ advancedFramingEnabled: false, draftCropConfig: DEFAULT_CROP_CONFIG });
  const collapsedHtml = renderWithStore(<VideoPicker />);
  assert.match(collapsedHtml, /Enable Advanced Option/);
  const advIdx = collapsedHtml.indexOf("Enable Advanced Option");
  const termsIdx = collapsedHtml.indexOf("I confirm I own this content");
  assert.ok(advIdx > 0 && advIdx < termsIdx, "Advanced option must appear above terms confirmation");
  assert.doesNotMatch(collapsedHtml, /Center Alignment \(No Facecam\)/);

  useAppStore.setState({
    advancedFramingEnabled: true,
    draftCropConfig: { ...DEFAULT_CROP_CONFIG, mode: "gaming_top_facecam" },
  });
  const expandedHtml = renderWithStore(<VideoPicker />);
  assert.match(expandedHtml, /Center Alignment \(No Facecam\)/);
  assert.match(expandedHtml, /Top Facecam \+ Gameplay/);
  assert.match(expandedHtml, /Bottom Facecam \+ Gameplay/);
});

test("DemoStudioPanel renders crop controls, trending presets, colors, and editable text", () => {
  const html = renderToStaticMarkup(
    <DemoStudioPanel
      cropConfig={{ ...DEFAULT_CROP_CONFIG, mode: "gaming_top_facecam" }}
      captionConfig={{ ...DEFAULT_CAPTION_CONFIG, preset: "hormozi", highlight_color: "#39FF14" }}
      outputFormat="9:16"
      source={null}
      onChangeCrop={() => undefined}
      onChangeCaption={() => undefined}
    />,
  );
  assert.match(html, /Demo Studio Panel/);
  assert.match(html, /Demo Mode/);
  assert.match(html, /16:9 Gameplay/);
  assert.match(html, /Facecam/);
  assert.match(html, /Swap Top \/ Bottom/);

  const captionTabHtml = renderToStaticMarkup(
    <DemoStudioPanel
      cropConfig={{ ...DEFAULT_CROP_CONFIG, mode: "auto" }}
      captionConfig={{ ...DEFAULT_CAPTION_CONFIG, preset: "hormozi", highlight_color: "#39FF14" }}
      outputFormat="9:16"
      source={null}
      onChangeCrop={() => undefined}
      onChangeCaption={() => undefined}
      words={[
        { word: "HELLO", start: 0.0, end: 0.4, probability: 1 },
        { word: "WORLD", start: 0.4, end: 0.9, probability: 1 },
      ]}
      onChangeWords={() => undefined}
    />,
  );
  assert.match(captionTabHtml, /MrBeast Pop/);
  assert.match(captionTabHtml, /Hormozi Neon/);
  assert.match(captionTabHtml, /Edit Clip Subtitles/);
  assert.match(captionTabHtml, /#39FF14/);
});

test("ClipCard displays Studio edit button and GAMING/CENTER badges", () => {
  const gamingClip: Clip = {
    id: "c1",
    project_id: "p1",
    title: "01 · Clutch",
    start_time: 0,
    end_time: 20,
    hook_score: 92,
    rationale: "Nice",
    detection_provider: "Gemini",
    layout_type: "gaming_split",
    output_format: "9:16",
    status: "ready",
    video_path: "",
    thumb_path: "",
    subtitle_path: "",
    error: "",
    created_at: new Date().toISOString(),
  };
  const html = renderToStaticMarkup(
    <ClipCard clip={gamingClip} onOpen={() => undefined} onPublish={() => undefined} />,
  );
  assert.match(html, /GAMING/);
  assert.match(html, /Edit crop &amp; captions in Studio/);
});
