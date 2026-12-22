/* Whisper transcription runs locally in a dedicated browser worker. */
import { pipeline, env } from "https://cdn.jsdelivr.net/npm/@huggingface/transformers@3.7.2";
env.allowLocalModels = false;
env.useBrowserCache = true;
env.backends.onnx.wasm.numThreads = 1;
let transcriber;

function expandSegmentTimestamps(chunks) {
  const words = [];
  for (const chunk of chunks || []) {
    const timestamp = chunk.timestamp;
    if (!Array.isArray(timestamp) || timestamp[0] == null || timestamp[1] == null) continue;
    const parts = String(chunk.text || "").trim().split(/\\s+/).filter(Boolean);
    if (!parts.length) continue;
    const weights = parts.map(word => Math.max(1, word.length));
    const total = weights.reduce((sum, weight) => sum + weight, 0);
    let cursor = timestamp[0];
    parts.forEach((word, index) => {
      const start = cursor;
      const end = index === parts.length - 1
        ? timestamp[1]
        : start + (timestamp[1] - timestamp[0]) * weights[index] / total;
      words.push({ text: word, timestamp: [start, end] });
      cursor = end;
    });
  }
  return words;
}

self.onmessage = async (event) => {
  const { id, audio, language } = event.data || {};
  try {
    if (!transcriber) {
      transcriber = await pipeline("automatic-speech-recognition", "onnx-community/whisper-tiny", {
        device: "wasm", dtype: "q8",
        progress_callback: p => self.postMessage({ id, type: "progress", progress: p })
      });
    }

    const options = {
      task: "transcribe",
      ...(language && language !== "auto" ? { language } : {}),
      chunk_length_s: 30,
      stride_length_s: 5
    };

    let result;
    let timingMode = "word";
    try {
      result = await transcriber(audio, {
        ...options,
        return_timestamps: "word"
      });
    } catch (error) {
      const message = error && error.message ? error.message : String(error);
      if (!/cross attentions|output_attentions|extract timestamps/i.test(message)) throw error;

      // This model export lacks cross-attention outputs. Retry using Whisper's
      // native segment timestamps, then estimate per-word positions within each segment.
      self.postMessage({
        id,
        type: "progress",
        progress: { status: "Word timing unavailable; sentence timing fallback running…" }
      });
      result = await transcriber(audio, {
        ...options,
        return_timestamps: true
      });
      const segments = Array.isArray(result.chunks) ? result.chunks : [];
      result = {
        ...result,
        chunks: expandSegmentTimestamps(segments),
        timingMode: "estimated"
      };
      timingMode = "estimated";
    }

    self.postMessage({ id, type: "complete", result, timingMode });
  } catch (error) {
    self.postMessage({ id, type: "error", message: error && error.message ? error.message : String(error) });
  }
};
