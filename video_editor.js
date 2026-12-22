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
        byId("veTranscript").value=result.text||wordChunks.map(x=>x.text||"").join("").trim();
        byId("veProgressBar").style.width="100%";byId("veTranscribeBtn").disabled=false;
        setAiStatus(data.timingMode==="estimated"
          ? "Transcription complete. Word timings segment duration se estimate ki gayi hain; subtitle timing ko preview mein check karein."
          : "Transcription complete. Transcript edit kar sakte hain.");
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
    if(byId("vePreview").duration>600)return setAiStatus("Mobile browser par transcription ke liye 10 minute se chhoti video select karein.",true);
    const Ctx=window.AudioContext||window.webkitAudioContext;
    if(!Ctx)return setAiStatus("Is browser mein audio decoding supported nahi.",true);
    const button=byId("veTranscribeBtn");button.disabled=true;
    byId("veProgress").hidden=false;byId("veProgressBar").style.width="2%";
    setAiStatus("Transcription start ho rahi hai…");
    try{
      setAiStatus("Audio browser memory mein decode ho rahi hai…");
      const context=new Ctx(),buffer=await context.decodeAudioData(await file.arrayBuffer());
      const targetRate=16000,mono=new Float32Array(Math.ceil(buffer.duration*targetRate));
      const channels=Array.from({length:buffer.numberOfChannels},(_,i)=>buffer.getChannelData(i));
      const ratio=buffer.sampleRate/targetRate;
      for(let i=0;i<mono.length;i++){
        const pos=i*ratio,a=Math.floor(pos),b=Math.min(a+1,buffer.length-1),f=pos-a;
        let sample=0;channels.forEach(ch=>sample+=ch[a]*(1-f)+ch[b]*f);mono[i]=sample/channels.length;
      }
      await context.close();setAiStatus("Whisper Tiny model browser mein load/download ho raha hai. Pehli baar kaafi waqt lag sakta hai…");
      setAiStatus("AI model worker start ho raha hai…");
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


  async function exportEditedVideo() {
    const video=byId("vePreview"),button=byId("veExportBtn"),file=byId("veFileInput").files&&byId("veFileInput").files[0];
    if(!file||!Number.isFinite(video.duration))return setAiStatus("Pehle video load karein.",true);
    if(!window.MediaRecorder||!HTMLCanvasElement.prototype.captureStream)return setAiStatus("Is browser mein local video export supported nahi hai. Latest Chrome try karein.",true);
    if(video.duration>600)return setAiStatus("Mobile browser stability ke liye 10 minute se chhoti video export karein.",true);
    const ratio=byId("veOutputRatio").value;
    let width=720,height=1280;
    if(ratio==="16:9"){width=1280;height=720;}
    else if(ratio==="original"){width=Math.min(1920,video.videoWidth);height=Math.round(width*video.videoHeight/video.videoWidth);}
    const canvas=document.createElement("canvas");canvas.width=width;canvas.height=height;
    const ctx=canvas.getContext("2d",{alpha:false});
    if(!ctx)return setAiStatus("Canvas start nahi ho paya.",true);
    const Ctx=window.AudioContext||window.webkitAudioContext;
    if(!Ctx)return setAiStatus("Audio export ke liye Web Audio supported nahi.",true);
    button.disabled=true;setAiStatus("Browser mein video render ho rahi hai. Tab ko open rakhein…");
    if(!exportAudioContext) { exportAudioContext=new Ctx(); exportAudioSource=exportAudioContext.createMediaElementSource(video); exportAudioSource.connect(exportAudioContext.destination); }
    const audioCtx=exportAudioContext,source=exportAudioSource,destination=audioCtx.createMediaStreamDestination();
    source.connect(destination);
    const stream=canvas.captureStream(30);
    destination.stream.getAudioTracks().forEach(track=>stream.addTrack(track));
    const types=["video/mp4;codecs=avc1.42E01E,mp4a.40.2","video/mp4","video/webm;codecs=vp9,opus","video/webm;codecs=vp8,opus","video/webm"];
    const mime=types.find(type=>MediaRecorder.isTypeSupported(type))||"";
    let recorder;
    try{recorder=new MediaRecorder(stream,mime?{mimeType:mime,videoBitsPerSecond:5000000}:undefined);}
    catch(error){button.disabled=false;source.disconnect(destination);return setAiStatus("Recorder start nahi hua: "+error.message,true);}
    const chunks=[];recorder.ondataavailable=e=>{if(e.data&&e.data.size)chunks.push(e.data);};
    const stopped=new Promise(resolve=>{recorder.onstop=resolve;recorder.onerror=resolve;});
    const selectedCuts=silenceCuts.filter(c=>c.keep).sort((a,b)=>a.start-b.start);
    let cancelled=false,frame=0;
    const draw=()=>{
      const vw=video.videoWidth,vh=video.videoHeight,scale=Math.max(width/vw,height/vh),dw=vw*scale,dh=vh*scale;
      ctx.fillStyle="#000";ctx.fillRect(0,0,width,height);
      const zoom=Number(byId("veZoom").value)/100;
      const sw=dw*zoom,sh=dh*zoom;ctx.drawImage(video,(width-sw)/2,(height-sh)/2,sw,sh);
      const now=video.currentTime;
      let caption="";
      if(wordChunks.length){
        const active=wordChunks.filter(x=>Array.isArray(x.timestamp)&&x.timestamp[0]!=null&&x.timestamp[1]!=null&&now>=x.timestamp[0]&&now<=x.timestamp[1]);
        if(byId("veSubtitleMode").value==="word")caption=active.map(x=>(x.text||"").trim()).join(" ").trim();
        else {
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
        const style=byId("veSubtitleStyle").value;ctx.lineWidth=Math.max(3,font*.12);ctx.strokeStyle="rgba(0,0,0,.9)";ctx.fillStyle=style==="clean"?"#fff":style==="bold"?"#fff":style==="karaoke"?"#fff":"#ffe44d";
        lines.slice(0,3).forEach((line,i)=>{const yy=y+(i-(Math.min(lines.length,3)-1)/2)*font*1.2;ctx.strokeText(line,width/2,yy);ctx.fillText(line,width/2,yy);});
      }
    };
    try{
      await audioCtx.resume();video.currentTime=0;await video.play();
      recorder.start(500);
      await new Promise(resolve=>{
        const tick=()=>{
          if(cancelled||video.ended){resolve();return;}
          const cut=selectedCuts.find(c=>video.currentTime>=c.start&&video.currentTime<c.end);
          if(cut){video.currentTime=cut.end;draw();}
          else draw();
          byId("veAiStatus").textContent="Rendering "+Math.min(100,Math.round(video.currentTime/video.duration*100))+"% — device par processing";
          frame=requestAnimationFrame(tick);
        };tick();
      });
      if(recorder.state!=="inactive")recorder.stop();await stopped;
      const blob=new Blob(chunks,{type:recorder.mimeType||mime||"video/webm"});
      if(!blob.size)throw new Error("Export file empty bani.");
      const url=URL.createObjectURL(blob),link=byId("veExportDownload");
      if(link.dataset.url)URL.revokeObjectURL(link.dataset.url);
      link.dataset.url=url;link.href=url;link.download="trendradar-edited-video."+(blob.type.includes("mp4")?"mp4":"webm");
      link.textContent="Download edited "+(blob.type.includes("mp4")?"MP4":"WebM");link.hidden=false;
      setAiStatus("Export ready. "+(blob.type.includes("mp4")?"MP4":"WebM")+" · "+formatBytes(blob.size)+". Download karein.");
    }catch(error){if(recorder.state!=="inactive")recorder.stop();await stopped;setAiStatus("Export fail: "+error.message,true);}
    finally{cancelAnimationFrame(frame);video.pause();stream.getTracks().forEach(t=>t.stop());source.disconnect(destination);button.disabled=false;}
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
