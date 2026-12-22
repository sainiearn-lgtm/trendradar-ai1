/* Whisper transcription runs locally in a dedicated browser worker. */
import { pipeline, env } from "https://cdn.jsdelivr.net/npm/@huggingface/transformers@3.7.2";
env.allowLocalModels = false;
env.useBrowserCache = true;
env.backends.onnx.wasm.numThreads = 1;
let transcriber;
self.onmessage = async (event) => {
  const { id, audio, language } = event.data || {};
  try {
    if (!transcriber) {
      transcriber = await pipeline("automatic-speech-recognition", "onnx-community/whisper-tiny", {
        device: "wasm", dtype: "q8",
        progress_callback: p => self.postMessage({ id, type: "progress", progress: p })
      });
    }
    const result = await transcriber(audio, {
      task: "transcribe",
      ...(language && language !== "auto" ? { language } : {}),
      chunk_length_s: 30,
      stride_length_s: 5,
      return_timestamps: "word"
    });
    self.postMessage({ id, type: "complete", result });
  } catch (error) {
    self.postMessage({ id, type: "error", message: error && error.message ? error.message : String(error) });
  }
};
