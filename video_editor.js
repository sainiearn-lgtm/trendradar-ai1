/* TrendRadar AI Video Editor Studio — Phase 1
 * All file handling and preview happen locally in the user's browser.
 * This module does not upload video data or call the backend.
 */
(() => {
  "use strict";
  const byId = (id) => document.getElementById(id);
  const MAX_BYTES = 500 * 1024 * 1024;
  const ALLOWED_TYPES = new Set(["video/mp4", "video/webm", "video/quicktime"]);
  const ALLOWED_EXTENSIONS = new Set(["mp4", "webm", "mov"]);
  let objectUrl = "";

  function validateVideoFile(file) {
    if (!file) return { ok: false, message: "Pehle video file select karein." };
    const ext = (file.name.split(".").pop() || "").toLowerCase();
    if (!ALLOWED_TYPES.has(file.type) && !ALLOWED_EXTENSIONS.has(ext)) {
      return { ok: false, message: "Sirf MP4, WebM ya MOV video select karein." };
    }
    if (file.size <= 0) return { ok: false, message: "Ye file empty hai. Dusri video select karein." };
    if (file.size > MAX_BYTES) return { ok: false, message: "Video 500 MB se badi hai. Chhoti video select karein." };
    return { ok: true, message: "File validation successful." };
  }

  function formatBytes(bytes) {
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  }
  function formatDuration(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) return "Unknown";
    const whole = Math.floor(seconds);
    return Math.floor(whole / 60) + ":" + String(whole % 60).padStart(2, "0");
  }

  function init() {
    const input = byId("veFileInput");
    const video = byId("vePreview");
    const status = byId("veStatus");
    const drop = byId("veDrop");
    if (!input || !video || !status || !drop) return;
    const setStatus = (message, error = false) => {
      status.textContent = message;
      status.classList.toggle("error", error);
    };
    const clearPreview = () => {
      video.pause();
      video.removeAttribute("src");
      video.load();
      video.hidden = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      objectUrl = "";
      byId("veFileName").textContent = "—";
      byId("veFileSize").textContent = "—";
      byId("veDuration").textContent = "—";
      byId("veResolution").textContent = "—";
    };
    const loadFile = (file) => {
      const result = validateVideoFile(file);
      if (!result.ok) { setStatus(result.message, true); input.value = ""; return; }
      clearPreview();
      objectUrl = URL.createObjectURL(file);
      video.src = objectUrl;
      video.hidden = false;
      byId("veFileName").textContent = file.name;
      byId("veFileSize").textContent = formatBytes(file.size);
      byId("veDuration").textContent = "Reading…";
      byId("veResolution").textContent = "Reading…";
      byId("veWorkspace").hidden = false;
      video.onloadedmetadata = () => {
        byId("veDuration").textContent = formatDuration(video.duration);
        byId("veResolution").textContent = video.videoWidth + " × " + video.videoHeight;
        setStatus("Video browser mein load ho gayi. File aapke device par hi hai.");
      };
      video.onerror = () => {
        clearPreview();
        setStatus("Browser is video format ko preview nahi kar pa raha. MP4 (H.264) ya WebM try karein.", true);
      };
      setStatus("Video local preview ke liye load ho rahi hai…");
    };
    input.addEventListener("change", () => loadFile(input.files && input.files[0]));
    byId("veClearBtn").addEventListener("click", () => {
      input.value = "";
      clearPreview();
      setStatus("Video clear kar di gayi.");
    });
    ["dragenter", "dragover"].forEach(type => drop.addEventListener(type, event => {
      event.preventDefault(); drop.classList.add("dragover");
    }));
    ["dragleave", "drop"].forEach(type => drop.addEventListener(type, event => {
      event.preventDefault(); drop.classList.remove("dragover");
    }));
    drop.addEventListener("drop", event => {
      const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
      if (file) loadFile(file);
    });
    window.addEventListener("beforeunload", () => { if (objectUrl) URL.revokeObjectURL(objectUrl); });
  }

  window.TrendRadarVideoEditor = Object.freeze({ validateVideoFile, formatBytes, formatDuration });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
