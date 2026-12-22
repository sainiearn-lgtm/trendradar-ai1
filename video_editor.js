/* TrendRadar AI Video Editor Studio — browser-only processing. */
(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const MAX_BYTES = 500 * 1024 * 1024;
  const ALLOWED_TYPES = new Set(["video/mp4", "video/webm", "video/quicktime"]);
  const ALLOWED_EXTENSIONS = new Set(["mp4", "webm", "mov"]);
  let objectUrl = "", worker = null, wordChunks = [], silenceCuts = [], exportAudioContext = null, exportAudioSource = null;

  function validateVideoFile(file) {
    if (!file) return {ok:false,message:"Pehle video file select karein."};
    const ext=(file.name.split(".").pop()||"").toLowerCase();
    if (!ALLOWED_TYPES.has(file.type) && !ALLOWED_EXTENSIONS.has(ext)) return {ok:false,message:"Sirf MP4, WebM ya MOV video select karein."};
    if (file.size<=0) return {ok:false,message:"Ye file empty hai."};
    if (file.size>MAX_BYTES) return {ok:false,message:"Video 500 MB se badi hai."};
    return {ok:true,message:"File validation successful."};
  }
  function formatBytes(bytes) {
    if(bytes<1024*1024)return (bytes/1024).toFixed(1)+" KB";
    return (bytes/(1024*1024)).toFixed(1)+" MB";
  }
  function formatDuration(seconds) {
    if(!Number.isFinite(seconds)||seconds<0)return "Unknown";
    const n=Math.floor(seconds);return Math.floor(n/60)+":"+String(n%60).padStart(2,"0");
  }
  const setStatus=(message,error=false)=>{
    const el=byId("veStatus");if(el){el.textContent=message;el.classList.toggle("error",error);}
  };
  const setAiStatus=(message,error=false)=>{
    const el=byId("veAiStatus");if(el){el.textContent=message;el.classList.toggle("error",error);}
  };
  function clearPreview() {
    const video=byId("vePreview");video.pause();video.removeAttribute("src");video.load();video.hidden=true;
    if(objectUrl)URL.revokeObjectURL(objectUrl);objectUrl="";
    ["veFileName","veFileSize","veDuration","veResolution"].forEach(id=>byId(id).textContent="—");
    byId("veWorkspace").hidden=true;
  }
  function loadFile(file) {
    const result=validateVideoFile(file);
    if(!result.ok){setStatus(result.message,true);byId("veFileInput").value="";return;}
    clearPreview();
    const video=byId("vePreview");objectUrl=URL.createObjectURL(file);video.src=objectUrl;video.hidden=false;
    byId("veWorkspace").hidden=false;
    byId("veFileName").textContent=file.name;byId("veFileSize").textContent=formatBytes(file.size);
    byId("veDuration").textContent="Reading…";byId("veResolution").textContent="Reading…";
    video.onloadedmetadata=()=>{
      byId("veDuration").textContent=formatDuration(video.duration);
      byId("veResolution").textContent=video.videoWidth+" × "+video.videoHeight;
      setStatus("Video browser mein load ho gayi. File device par hi hai.");
    };
    video.onerror=()=>{setStatus("Browser format preview nahi kar pa raha. MP4 (H.264) ya WebM try karein.",true);};
    setStatus("Video local preview ke liye load ho rahi hai…");
    setAiStatus("Video ready. Ab local transcription ya silence scan kar sakte hain.");
  }
  function initUpload() {
    const input=byId("veFileInput"),drop=byId("veDrop");
    if(!input||!drop)return;
    input.addEventListener("change",()=>loadFile(input.files&&input.files[0]));
    byId("veClearBtn").addEventListener("click",()=>{input.value="";clearPreview();setStatus("Video clear kar di gayi.");});
    ["dragenter","dragover"].forEach(t=>drop.addEventListener(t,e=>{e.preventDefault();drop.classList.add("dragover");}));
    ["dragleave","drop"].forEach(t=>drop.addEventListener(t,e=>{e.preventDefault();drop.classList.remove("dragover");}));
    drop.addEventListener("drop",e=>{const file=e.dataTransfer&&e.dataTransfer.files&&e.dataTransfer.files[0];if(file){input.files=e.dataTransfer.files;loadFile(file);}});
    window.addEventListener("beforeunload",()=>{if(objectUrl)URL.revokeObjectURL(objectUrl);});
  }
  function makeWorker() {
    if(worker)return worker;
    worker=new Worker(new URL("./video_editor_worker.js",location.href),{type:"module"});
    worker.onmessage=({data})=>{
      if(data.type==="progress"){
        const p=data.progress||{},pct=Number(p.progress);
        byId("veProgress").hidden=false;
        if(Number.isFinite(pct))byId("veProgressBar").style.width=Math.max(0,Math.min(100,pct))+"%";
        setAiStatus((p.status||"Whisper model browser mein load ho raha hai…")+(Number.isFinite(pct)?" "+Math.round(pct)+"%":""));
      } else if(data.type==="complete"){
        const result=data.result||{};wordChunks=Array.isArray(result.chunks)?result.chunks:[];
        const transcript=(result.text||wordChunks.map(x=>x.text||"").join(" ")).trim();
        byId("veTranscript").value=transcript;
        byId("veProgressBar").style.width="100%";byId("veTranscribeBtn").disabled=false;
        if(!transcript||!wordChunks.length){
          setAiStatus("Voice clear detect nahi hui. Language Auto/Hindi/English badal kar, volume badhakar ya chhoti clip upload karke try karein.",true);
        } else {
          setAiStatus(data.timingMode==="estimated"
            ? "Voice detect ho gayi. Word timings estimate hain; subtitle timing preview mein check karein."
            : "Voice detect ho gayi. Transcript edit kar sakte hain.");
        }
        updateSubtitlePreview();
      } else if(data.type==="error"){
        byId("veTranscribeBtn").disabled=false;setAiStatus("Transcription error: "+data.message,true);
      }
    };
    worker.onerror=e=>{
      byId("veTranscribeBtn").disabled=false;
      setAiStatus("AI worker load nahi hua. Internet/CDN connection check karein, phir page reload karke retry karein. "+(e.message||""),true);
      if(worker){worker.terminate();worker=null;}
      e.preventDefault();
    };
    worker.onmessageerror=()=>{
      byId("veTranscribeBtn").disabled=false;
      setAiStatus("AI worker se response read nahi hua. Page reload karke dobara try karein.",true);
    };
    return worker;
  }
  async function transcribeLocally() {
    const file=byId("veFileInput").files&&byId("veFileInput").files[0];
    if(!file)return setAiStatus("Pehle video select karein.",true);
    if(!Number.isFinite(byId("vePreview").duration)||byId("vePreview").readyState<1)return setAiStatus("Video metadata abhi load nahi hui. 2 second rukkar dobara try karein.",true);
    if(byId("vePreview").duration>180)return setAiStatus("Mobile browser par reliable voice detection ke liye 3 minute se chhoti video select karein.",true);
    const Ctx=window.AudioContext||window.webkitAudioContext;
    if(!Ctx)return setAiStatus("Is browser mein audio decoding supported nahi.",true);
    const button=byId("veTranscribeBtn");button.disabled=true;
    byId("veProgress").hidden=false;byId("veProgressBar").style.width="2%";
    setAiStatus("Transcription start ho rahi hai…");
    try{
      setAiStatus("Audio browser memory mein decode ho rahi hai…");
      const context=new Ctx();
      let buffer;
      try { buffer=await context.decodeAudioData(await file.arrayBuffer()); }
      finally { if(context.state!=="closed") await context.close(); }
      if(!buffer||!buffer.length||!buffer.numberOfChannels)throw new Error("Video mein readable audio track nahi mila. Audio ke saath video upload karein.");
      const targetRate=16000,mono=new Float32Array(Math.ceil(buffer.duration*targetRate));
      const channels=Array.from({length:buffer.numberOfChannels},(_,i)=>buffer.getChannelData(i));
      const ratio=buffer.sampleRate/targetRate;
      let peak=0,energy=0;
      for(let i=0;i<mono.length;i++){
        const pos=i*ratio,a=Math.floor(pos),b=Math.min(a+1,buffer.length-1),f=pos-a;
        let sample=0;for(const ch of channels)sample+=ch[a]*(1-f)+ch[b]*f;
        sample/=channels.length;mono[i]=sample;const abs=Math.abs(sample);if(abs>peak)peak=abs;energy+=sample*sample;
      }
      const rms=Math.sqrt(energy/Math.max(1,mono.length));
      if(peak<0.002||rms<0.0005)throw new Error("Audio bahut low ya silent lag rahi hai. Video ka volume check karke dobara upload karein.");
      setAiStatus("Audio ready · "+Math.round(buffer.duration)+" sec · voice detect ho rahi hai…");
      makeWorker().postMessage({id:Date.now(),audio:mono,language:byId("veLanguage").value});
    }catch(error){
      button.disabled=false;
      setAiStatus("Transcription start nahi ho payi: "+(error&&error.message?error.message:String(error)),true);
    }
  }
  function syncEditedTranscript() {
    if(!wordChunks.length)return;
    const tokens=(byId("veTranscript").value||"").trim().split(/\s+/).filter(Boolean);
    if(!tokens.length){wordChunks=[];syncCaption();return;}
    wordChunks=wordChunks.map((chunk,index)=>({...chunk,text:tokens[Math.min(tokens.length-1,Math.floor(index*tokens.length/wordChunks.length))]}));
  }
  function updateSubtitlePreview() {
    const text=(byId("veTranscript").value||"").trim(),words=text.split(/\s+/).filter(Boolean);
    const mode=byId("veSubtitleMode").value,preview=byId("veSubtitlePreview");
    const firstSentence=(text.match(/^[\s\S]*?[.!?।](?:\s|$)/)||[text])[0];
    preview.textContent=mode==="word"?(words.slice(0,3).join(" ")||"Subtitle preview"):(firstSentence.slice(0,100)||"Subtitle preview");
    preview.className="ve-subtitle-preview "+byId("veSubtitleStyle").value;
    preview.style.fontSize=byId("veFontSize").value+"px";
    preview.style.paddingBottom=Math.max(4,(100-Number(byId("veSubtitlePosition").value))/2)+"px";
    syncCaption();
  }
  async function detectSilence() {
    const file=byId("veFileInput").files&&byId("veFileInput").files[0];
    if(!file)return setAiStatus("Pehle video select karein.",true);
    const Ctx=window.AudioContext||window.webkitAudioContext;if(!Ctx)return setAiStatus("Audio analysis supported nahi.",true);
    try{
      setAiStatus("Silence scan ho raha hai — processing device par hi hai…");
      const ctx=new Ctx(),audio=await ctx.decodeAudioData(await file.arrayBuffer()),data=audio.getChannelData(0);
      const rate=audio.sampleRate,frame=Math.floor(rate*.25),threshold=Number(byId("veSilenceThreshold").value);
      const spans=[];let start=-1;
      for(let i=0;i<data.length;i+=frame){
        const end=Math.min(data.length,i+frame);let sum=0,count=0;
        for(let k=i;k<end;k+=4){sum+=data[k]*data[k];count++;}
        const rms=Math.sqrt(sum/Math.max(1,count));
        if(rms<threshold){if(start<0)start=i/rate;}
        else if(start>=0){if(i/rate-start>=1)spans.push({start,end:i/rate,keep:true});start=-1;}
      }
      if(start>=0&&audio.duration-start>=1)spans.push({start,end:audio.duration,keep:true});
      await ctx.close();silenceCuts=spans;renderCuts();
      setAiStatus(spans.length?spans.length+" silence suggestion(s) found. Checkbox se select/unselect karein.":"1 second se lambi silence nahi mili.");
    }catch(error){setAiStatus("Silence scan failed: "+error.message,true);}
  }
  function renderCuts() {
    const box=byId("veCuts");box.textContent="";
    if(!silenceCuts.length){box.textContent="No silence suggestions yet.";return;}
    silenceCuts.forEach((cut,index)=>{
      const label=document.createElement("label");label.className="ve-cut";
      const check=document.createElement("input");check.type="checkbox";check.checked=cut.keep;check.addEventListener("change",()=>cut.keep=check.checked);
      const span=document.createElement("span");span.textContent="Suggested cut "+(index+1)+": "+formatDuration(cut.start)+" – "+formatDuration(cut.end)+" ("+(cut.end-cut.start).toFixed(1)+" sec)";
      label.append(check,span);box.append(label);
    });
  }

  function syncCaption() {
    const video=byId("vePreview"),caption=byId("veCaption");
    if(!video||!caption||!wordChunks.length){caption.hidden=true;return;}
    const time=video.currentTime,active=wordChunks.filter(x=>Array.isArray(x.timestamp)&&x.timestamp[0]!=null&&x.timestamp[1]!=null&&time>=x.timestamp[0]&&time<=x.timestamp[1]);
    if(!active.length){caption.hidden=true;return;}
    let words=active.map(x=>(x.text||"").trim()).filter(Boolean);
    if(byId("veSubtitleMode").value==="sentence"){
      const all=wordChunks.filter(x=>Array.isArray(x.timestamp)&&x.timestamp[0]!=null&&x.timestamp[0]<=time+2&&x.timestamp[1]>=time-4);
      words=all.map(x=>(x.text||"").trim()).filter(Boolean);
      let text="";
      for(let i=all.length-1;i>=0;i--){text=(all[i].text||"")+text;if(/[.!?।]/.test(all[i].text||""))break;}
      caption.textContent=(text||words.join("")).trim();
    } else caption.textContent=words.slice(-1)[0]||"";
    caption.className="ve-caption "+byId("veSubtitleStyle").value;
    caption.style.fontSize=byId("veFontSize").value+"px";
    caption.style.bottom=byId("veSubtitlePosition").value+"%";
    caption.hidden=!caption.textContent;
  }


  function waitForMediaEvent(target, eventName, timeoutMs=10000) {
    return new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>{cleanup();reject(new Error("Video "+eventName+" event timeout. Video file dobara load karke try karein."));},timeoutMs);
      const cleanup=()=>{clearTimeout(timer);target.removeEventListener(eventName,onEvent);target.removeEventListener("error",onError);};
      const onEvent=()=>{cleanup();resolve();};
      const onError=()=>{cleanup();reject(new Error("Video playback error: "+(target.error&&target.error.message||"unsupported media")));};
      target.addEventListener(eventName,onEvent,{once:true});target.addEventListener("error",onError,{once:true});
    });
  }

  async function exportEditedVideo() {
    const video=byId("vePreview"),button=byId("veExportBtn"),file=byId("veFileInput").files&&byId("veFileInput").files[0];
    if(!file||!Number.isFinite(video.duration)||video.readyState<2)return setAiStatus("Pehle video load hone dein, phir render karein.",true);
    if(!window.MediaRecorder||!HTMLCanvasElement.prototype.captureStream)return setAiStatus("Is browser mein local video export supported nahi hai. Latest Chrome try karein.",true);
    if(video.duration>600)return setAiStatus("Mobile browser stability ke liye 10 minute se chhoti video export karein.",true);
    const ratio=byId("veOutputRatio").value;
    let width=720,height=1280;
    if(ratio==="16:9"){width=1280;height=720;}
    else if(ratio==="original"){width=Math.min(1920,video.videoWidth);height=Math.round(width*video.videoHeight/video.videoWidth);}
    if(!video.videoWidth||!video.videoHeight)return setAiStatus("Video dimensions read nahi hui. Video dobara load karein.",true);
    const canvas=document.createElement("canvas");canvas.width=width;canvas.height=height;
    const ctx=canvas.getContext("2d",{alpha:false});
    if(!ctx)return setAiStatus("Canvas start nahi ho paya.",true);
    const Ctx=window.AudioContext||window.webkitAudioContext;
    if(!Ctx)return setAiStatus("Audio export ke liye Web Audio supported nahi.",true);
    button.disabled=true;setAiStatus("Browser mein video render ho rahi hai. Tab ko open rakhein…");
    let stream=null,recorder=null,destination=null,frame=0;
    try{
      if(!exportAudioContext||exportAudioContext.state==="closed"){
        exportAudioContext=new Ctx();
        exportAudioSource=exportAudioContext.createMediaElementSource(video);
        exportAudioSource.connect(exportAudioContext.destination);
      }
      const audioCtx=exportAudioContext,source=exportAudioSource;
      destination=audioCtx.createMediaStreamDestination();
      source.connect(destination);
      stream=canvas.captureStream(30);
      destination.stream.getAudioTracks().forEach(track=>stream.addTrack(track));
      const types=["video/mp4;codecs=avc1.42E01E,mp4a.40.2","video/mp4","video/webm;codecs=vp9,opus","video/webm;codecs=vp8,opus","video/webm"];
      const mime=types.find(type=>MediaRecorder.isTypeSupported(type))||"";
      recorder=new MediaRecorder(stream,mime?{mimeType:mime,videoBitsPerSecond:5000000}:undefined);
      const chunks=[];recorder.ondataavailable=e=>{if(e.data&&e.data.size)chunks.push(e.data);};
      const stopped=new Promise((resolve,reject)=>{
        recorder.addEventListener("stop",resolve,{once:true});
        recorder.addEventListener("error",()=>reject(new Error("Browser MediaRecorder error. Chrome mein dobara try karein.")),{once:true});
      });
      const selectedCuts=silenceCuts.filter(c=>c.keep).sort((a,b)=>a.start-b.start);
      const draw=()=>{
        const vw=video.videoWidth,vh=video.videoHeight,scale=Math.max(width/vw,height/vh),dw=vw*scale,dh=vh*scale;
        ctx.fillStyle="#000";ctx.fillRect(0,0,width,height);
        const zoom=Number(byId("veZoom").value)/100,sw=dw*zoom,sh=dh*zoom;
        ctx.drawImage(video,(width-sw)/2,(height-sh)/2,sw,sh);
        const now=video.currentTime;let caption="";
        if(wordChunks.length){
          const active=wordChunks.filter(x=>Array.isArray(x.timestamp)&&x.timestamp[0]!=null&&x.timestamp[1]!=null&&now>=x.timestamp[0]&&now<=x.timestamp[1]);
          if(byId("veSubtitleMode").value==="word")caption=active.map(x=>(x.text||"").trim()).join(" ").trim();
          else{
            const candidates=wordChunks.filter(x=>Array.isArray(x.timestamp)&&x.timestamp[0]!=null&&x.timestamp[0]<=now+2&&x.timestamp[1]>=now-4);
            for(let i=candidates.length-1;i>=0;i--){caption=(candidates[i].text||"")+caption;if(/[.!?।]/.test(candidates[i].text||""))break;}
            caption=caption.trim();
          }
        }
        if(caption){
          const font=Number(byId("veFontSize").value),y=height*Number(byId("veSubtitlePosition").value)/100;
          ctx.font="900 "+font+"px Arial, sans-serif";ctx.textAlign="center";ctx.textBaseline="middle";
          const maxWidth=width*.88,words=caption.split(/\s+/);let lines=[],line="";
          words.forEach(word=>{const test=line?line+" "+word:word;if(ctx.measureText(test).width>maxWidth&&line){lines.push(line);line=word;}else line=test;});if(line)lines.push(line);
          const style=byId("veSubtitleStyle").value;ctx.lineWidth=Math.max(3,font*.12);ctx.strokeStyle="rgba(0,0,0,.9)";ctx.fillStyle=style==="clean"||style==="bold"||style==="karaoke"?"#fff":"#ffe44d";
          lines.slice(0,3).forEach((line,i)=>{const yy=y+(i-(Math.min(lines.length,3)-1)/2)*font*1.2;ctx.strokeText(line,width/2,yy);ctx.fillText(line,width/2,yy);});
        }
      };
      await audioCtx.resume();
      video.pause();video.currentTime=0;
      if(video.currentTime!==0)await waitForMediaEvent(video,"seeked");
      draw();
      recorder.start(500);
      await new Promise(resolve=>{
        let done=false;
        const finish=()=>{if(done)return;done=true;cancelAnimationFrame(frame);resolve();};
        video.addEventListener("ended",finish,{once:true});
        const tick=async()=>{
          if(done)return;
          const cut=selectedCuts.find(c=>video.currentTime>=c.start&&video.currentTime<c.end);
          if(cut){
            video.pause();
            const seeked=waitForMediaEvent(video,"seeked",5000);
            video.currentTime=cut.end;
            try{await seeked;}catch(_){finish();return;}
            draw();
            try{await video.play();}catch(_){finish();return;}
          }else draw();
          byId("veAiStatus").textContent="Rendering "+Math.min(100,Math.round(video.currentTime/video.duration*100))+"% — device par processing";
          frame=requestAnimationFrame(tick);
        };
        video.play().then(()=>{draw();frame=requestAnimationFrame(tick);}).catch(()=>finish());
      });
      if(recorder.state!=="inactive")recorder.stop();
      await stopped;
      const blob=new Blob(chunks,{type:recorder.mimeType||mime||"video/webm"});
      if(!blob.size)throw new Error("Export file empty bani. Browser ne recording data nahi di.");
      const url=URL.createObjectURL(blob),link=byId("veExportDownload");
      if(link.dataset.url)URL.revokeObjectURL(link.dataset.url);
      link.dataset.url=url;link.href=url;link.download="trendradar-edited-video."+(blob.type.includes("mp4")?"mp4":"webm");
      link.textContent="Download edited "+(blob.type.includes("mp4")?"MP4":"WebM");link.hidden=false;
      setAiStatus("Export ready. "+(blob.type.includes("mp4")?"MP4":"WebM")+" · "+formatBytes(blob.size)+". Download karein.");
    }catch(error){
      if(recorder&&recorder.state!=="inactive"){try{recorder.stop();}catch(_){}}
      setAiStatus("Render fail: "+(error&&error.message?error.message:String(error)),true);
    }finally{
      cancelAnimationFrame(frame);video.pause();
      if(stream)stream.getTracks().forEach(t=>t.stop());
      if(destination&&exportAudioSource){try{exportAudioSource.disconnect(destination);}catch(_){}}
      button.disabled=false;
    }
  }

  function initAdvanced() {
    if(!byId("veTranscribeBtn"))return;
    byId("veTranscribeBtn").addEventListener("click",()=>{
      setAiStatus("Button click receive hua. Transcription start ho rahi hai…");
      transcribeLocally().catch(error=>{
        byId("veTranscribeBtn").disabled=false;
        setAiStatus("Transcription error: "+(error&&error.message?error.message:String(error)),true);
      });
    });
    byId("vePreview").addEventListener("timeupdate",syncCaption);
    byId("vePreview").addEventListener("seeked",syncCaption);
    byId("veTranscript").addEventListener("input",()=>{syncEditedTranscript();updateSubtitlePreview();});
    ["veSubtitleMode","veSubtitleStyle","veFontSize","veSubtitlePosition"].forEach(id=>byId(id).addEventListener("input",updateSubtitlePreview));
    byId("veDetectSilence").addEventListener("click",detectSilence);
    byId("veExportBtn").addEventListener("click",exportEditedVideo);
    byId("veResetEdits").addEventListener("click",()=>{
      silenceCuts=[];renderCuts();byId("veZoom").value="100";byId("vePreview").style.transform="";
      setAiStatus("Edit suggestions reset ho gaye.");
    });
    byId("veZoom").addEventListener("input",e=>{byId("vePreview").style.transform="scale("+Number(e.target.value)/100+")";});
    updateSubtitlePreview();
  }
  window.TrendRadarVideoEditor=Object.freeze({validateVideoFile,formatBytes,formatDuration});
  if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",()=>{initUpload();initAdvanced();});
  else{initUpload();initAdvanced();}
})();
