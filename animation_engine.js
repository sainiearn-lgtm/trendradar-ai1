/* TrendRadar AI · Professional 2D Cartoon Animation Engine
 * Browser-only renderer. Draws expressive illustrated characters, scene sets and props.
 * No backend video rendering, external asset fetches or third-party runtime dependencies.
 */
(() => {
  "use strict";
  const clamp = (v,a,b) => Math.max(a,Math.min(b,v));
  const rounded = (c,x,y,w,h,r,fill,stroke="#263c51",lw=3) => {
    c.beginPath(); c.roundRect(x,y,w,h,r); c.fillStyle=fill; c.fill();
    if (stroke) { c.lineWidth=lw; c.strokeStyle=stroke; c.stroke(); }
  };
  const line = (c,x1,y1,x2,y2,color="#263c51",width=5) => {
    c.beginPath(); c.moveTo(x1,y1); c.lineTo(x2,y2); c.strokeStyle=color;
    c.lineWidth=width; c.lineCap="round"; c.lineJoin="round"; c.stroke();
  };
  const ellipse = (c,x,y,rx,ry,fill,stroke="#263c51",lw=3) => {
    c.beginPath(); c.ellipse(x,y,rx,ry,0,0,Math.PI*2); c.fillStyle=fill; c.fill();
    if(stroke){c.lineWidth=lw;c.strokeStyle=stroke;c.stroke();}
  };
  const text = (c,s,x,y,size=15,color="#29445b",weight="700",align="center") => {
    c.fillStyle=color;c.font=weight+" "+size+"px Arial, sans-serif";c.textAlign=align;
    c.fillText(String(s).slice(0,48),x,y);
  };
  const roundRect = (c,x,y,w,h,r) => { c.beginPath(); c.roundRect(x,y,w,h,r); };
  const palette = {
    ink:"#24394d", skin:"#e7ad83", skin2:"#c98261", shirt:"#258c9b",
    shirt2:"#e0a44e", pants:"#334d69", shoe:"#24384d", white:"#fffdf7"
  };
  function gradient(c,x,y,w,h,a,b){
    const g=c.createLinearGradient(x,y,x+w,y+h);g.addColorStop(0,a);g.addColorStop(1,b);return g;
  }
  function drawBackdrop(c,w,h,kind,t,seed){
    const sets={
      factory:["#dcebf0","#a8c9d1","#d8e5df"],
      lab:["#dff0f4","#b8d7e4","#e8eee9"],
      space:["#101d3b","#26365e","#101b34"],
      history:["#f4dfbd","#d2a878","#a97b59"],
      nature:["#d9edf0","#a7d5bc","#719d7e"],
      city:["#d8e8f2","#b6cbdc","#91a9b9"]
    };
    const s=sets[kind]||sets.lab;
    c.fillStyle=gradient(c,0,0,w,h,s[0],s[1]);c.fillRect(0,0,w,h);
    // soft light and distant silhouettes
    for(let i=0;i<5;i++){
      const x=i*w*.24-20, hh=h*(.18+(i%3)*.045);
      c.fillStyle=s[2];c.globalAlpha=.38;c.fillRect(x,h*.57-hh,w*.19,hh);
      c.globalAlpha=1;
    }
    if(kind==="factory"||kind==="lab"){
      c.fillStyle="rgba(255,255,255,.5)";
      for(let i=0;i<4;i++){c.fillRect(w*(.08+i*.23),h*.13,w*.14,h*.18);}
      line(c,0,h*.64,w,h*.64,"#819ca8",5);
      c.fillStyle="#d4e0df";c.fillRect(0,h*.65,w,h*.35);
      for(let i=0;i<8;i++)line(c,i*w*.15,h*.66,(i-2)*w*.15,h,"rgba(102,132,145,.18)",2);
      // overhead pipes
      line(c,w*.04,h*.12,w*.95,h*.12,"#829da8",9);
      for(let i=0;i<4;i++)line(c,w*(.16+i*.22),h*.12,w*(.16+i*.22),h*.24,"#829da8",6);
    } else if(kind==="space"){
      for(let i=0;i<55;i++){
        const x=((i*7919+seed*13)%997)/997*w;
        const y=((i*3571+seed*7)%991)/991*h;
        ellipse(c,x,y,1.2+(i%3),1.2+(i%3),"rgba(255,255,255,"+(.35+.45*Math.abs(Math.sin(t+i)))+")",null);
      }
      ellipse(c,w*.82,h*.23,w*.12,w*.12,"#d5b6a0",null);
      ellipse(c,w*.79,h*.2,w*.12,w*.12,"rgba(29,48,85,.35)",null);
    } else if(kind==="history"){
      c.fillStyle="#c49a6c";c.fillRect(0,h*.65,w,h*.35);
      for(let i=0;i<3;i++){const x=w*(.08+i*.31);rounded(c,x,h*.35,w*.23,h*.31,8,"#b88d62","#795d48",4);line(c,x,h*.35,x+w*.115,h*.2,"#795d48",6);line(c,x+w*.23,h*.35,x+w*.115,h*.2,"#795d48",6);}
    } else if(kind==="nature"){
      c.fillStyle="#82aa82";c.fillRect(0,h*.68,w,h*.32);
      for(let i=0;i<5;i++){const x=i*w*.25+25;line(c,x,h*.69,x,h*.37,"#725b43",9);ellipse(c,x,h*.35,34,42,"#5c9a70",null);ellipse(c,x-18,h*.43,24,28,"#77b57d",null);}
      ellipse(c,w*.8,h*.17,35,35,"#f4d58d",null);
    } else {
      for(let i=0;i<5;i++){const x=i*w*.2+12;rounded(c,x,h*.34,w*.16,h*.32,4,"#8fa9bb","#718b9c",2);for(let j=0;j<3;j++)for(let k=0;k<3;k++)rounded(c,x+8+j*14,h*.39+k*25,8,13,"#dff1f3",2,null);}
      c.fillStyle="#9cb1bf";c.fillRect(0,h*.69,w,h*.31);
    }
  }
  function drawPerson(c,x,y,scale,t,role="worker",action="work",flip=false){
    c.save();c.translate(x,y);c.scale((flip?-1:1)*scale,scale);
    const walk=Math.sin(t*5)*5, bob=Math.sin(t*5)*2;
    // floor shadow
    ellipse(c,0,0,39,8,"rgba(36,57,77,.18)",null);
    // legs and shoes
    const legA=action==="walk"?walk:0, legB=action==="walk"?-walk:0;
    line(c,-10,-58,-15+legA,-12,palette.pants,13);
    line(c,10,-58,16+legB,-12,palette.pants,13);
    line(c,-15+legA,-12,-27+legA,-8,palette.shoe,12);
    line(c,16+legB,-12,28+legB,-8,palette.shoe,12);
    // torso
    rounded(c,-25,-132+bob,50,77,15,role==="scientist"?"#f6f7f3":role==="explorer"?"#b77b4c":palette.shirt,palette.ink,3);
    if(role==="scientist"){line(c,0,-126,0,-62,"#9bb9bd",3);rounded(c,-7,-111,14,18,3,"#fff","#9bb9bd",1);}
    if(role==="worker"){rounded(c,-16,-116,32,14,3,"#e8c66f","#7d6b4b",2);}
    // neck, head, ears
    rounded(c,-7,-151,14,19,5,palette.skin,palette.ink,2);
    ellipse(c,0,-177+bob,28,31,palette.skin,palette.ink,3);
    ellipse(c,-28,-177,6,9,palette.skin,palette.ink,2);ellipse(c,28,-177,6,9,palette.skin,palette.ink,2);
    // hair / hat
    if(role==="worker"){
      rounded(c,-29,-205,58,15,7,"#e7b84f",palette.ink,3);
      rounded(c,-21,-218,42,18,7,"#e7b84f",palette.ink,3);
    } else {
      c.beginPath();c.moveTo(-27,-183);c.quadraticCurveTo(-34,-219,-4,-212);c.quadraticCurveTo(25,-220,29,-187);c.quadraticCurveTo(10,-201,-3,-195);c.quadraticCurveTo(-16,-188,-27,-183);c.fillStyle=role==="scientist"?"#4c5360":"#473b36";c.fill();c.strokeStyle=palette.ink;c.lineWidth=3;c.stroke();
    }
    // eyes, brows, mouth
    ellipse(c,-10,-179,3.2,4.5,"#26384a",null);ellipse(c,10,-179,3.2,4.5,"#26384a",null);
    line(c,-15,-188,-7,-190,"#5a4037",2);line(c,7,-190,15,-188,"#5a4037",2);
    c.beginPath();c.arc(0,-165,action==="talk"||action==="explain"?7+Math.sin(t*9)*1.5:5,.15,Math.PI-.15);c.strokeStyle="#9a554b";c.lineWidth=2.5;c.stroke();
    // arms: animated gesture
    const gesture=action==="explain"||action==="talk";
    line(c,-22,-122,-39,-91+(gesture?Math.sin(t*3)*7:0),palette.skin,11);
    line(c,-39,-91+(gesture?Math.sin(t*3)*7:0),-48-(gesture?7:0),-76,palette.skin,9);
    line(c,22,-122,39,-94+(action==="work"?Math.sin(t*4)*8:0),palette.skin,11);
    line(c,39,-94,action==="work"?48:50,action==="work"?-80:-104,palette.skin,9);
    ellipse(c,-48-(gesture?7:0),-76,7,8,palette.skin,palette.ink,2);
    ellipse(c,action==="work"?48:50,action==="work"?-80:-104,7,8,palette.skin,palette.ink,2);
    c.restore();
  }
  function drawMachine(c,x,y,w,h,t,kind="conveyor"){
    c.save();
    rounded(c,x,y,w,h,12,"#718b9a","#29445a",4);
    rounded(c,x+8,y+8,w-16,h*.22,6,"#d7e5e8","#29445a",2);
    if(kind==="conveyor"){
      line(c,x+12,y+h*.68,x+w-12,y+h*.68,"#243c52",8);
      for(let i=0;i<7;i++){const xx=x+18+i*(w-36)/6;ellipse(c,xx,y+h*.72,7,7,"#e0b45c","#344d5d",2);}
      for(let i=0;i<4;i++){rounded(c,x+22+i*(w-70)/4,y+h*.36,30,25,5,["#3a9aa4","#d9b65c","#5e7ea0"][i%3],"#29445a",2);}
    }else{
      rounded(c,x+w*.32,y+h*.25,w*.36,h*.47,9,"#d8e8ec","#29445a",3);
      ellipse(c,x+w*.5,y+h*.47,15,15,"#3b9ba8","#29445a",2);
      line(c,x+w*.5,y+5,x+w*.5,y+h*.23,"#d9b35e",5);
    }
    c.restore();
  }
  function drawPhone(c,x,y,s,t,open=false){
    c.save();c.translate(x,y);c.scale(s,s);
    rounded(c,-40,-75,80,150,13,"#27394d","#172b40",4);
    rounded(c,-34,-68,68,136,9,"#b8e1e8","#172b40",2);
    rounded(c,-14,-63,28,5,3,"#26384a",null);
    // screen highlights
    c.fillStyle="rgba(255,255,255,.42)";c.beginPath();c.moveTo(-27,-48);c.lineTo(-7,-48);c.lineTo(-27,22);c.closePath();c.fill();
    ellipse(c,0,58,4,4,"#52687b",null);
    if(open){
      rounded(c,-95,-68,48,136,8,"#d7e6e9","#263b50",3);
      rounded(c,47,-68,48,136,8,"#9bc5ce","#263b50",3);
      line(c,-46,-55,46,-55,"#d2a65d",3);
    }
    c.restore();
  }
  function drawChip(c,x,y,t){
    rounded(c,x-47,y-36,94,72,9,"#29435c","#172e45",4);
    for(let i=0;i<7;i++){line(c,x-34+i*11,y-36,x-34+i*11,y-49,"#d8b25d",4);line(c,x-34+i*11,y+36,x-34+i*11,y+49,"#d8b25d",4);}
    for(let i=0;i<4;i++){line(c,x-47,y-22+i*14,x-60,y-22+i*14,"#d8b25d",4);line(c,x+47,y-22+i*14,x+60,y-22+i*14,"#d8b25d",4);}
    rounded(c,x-22,y-16,44,32,4,"#3d7185","#80c8d0",2);
    text(c,"CPU",x,y+5,15,"#f5f7ef");
    for(let i=0;i<8;i++){const a=t*2+i*.8;ellipse(c,x+Math.cos(a)*68,y+Math.sin(a)*42,2.5,2.5,"#f4d58a",null);}
  }
  function drawScene(c,w,h,brief,scene,index,total,p,time){
    const topic=(brief.topic+" "+(scene.visual_description||"")+" "+(scene.narration||"")+" "+(scene.image_search_query||"")).toLowerCase();
    const kind=/black hole|blackhole|space|planet|galaxy|solar system|अंतरिक्ष|ग्रह|ब्लैक होल/.test(topic)?"space":
      /history|king|empire|war|इतिहास|राजा|साम्राज्य/.test(topic)?"history":
      /forest|nature|animal|ocean|volcano|जंगल|समुद्र|जानवर/.test(topic)?"nature":
      /city|भारत|india|देश|शहर|map/.test(topic)?"city":
      /factory|phone|mobile|smartphone|manufactur|assembly|फोन|मोबाइल|कारखाना/.test(topic)?"factory":"lab";
    drawBackdrop(c,w,h,kind,time,(index+1)*17);
    const beat=Math.sin(time*2.1);
    // camera drift gives scenes a composed, animated feel
    c.save();
    const zoom=1.015+Math.sin(time*.7)*.012;
    c.translate(w*.5,h*.48);c.scale(zoom,zoom);c.translate(-w*.5+Math.sin(time*.25)*5,-h*.48);
    if(kind==="space"){
      // planet with orbital ring and a scientist explaining
      ellipse(c,w*.66,h*.43,105,105,gradient(c,w*.55,h*.33,190,190,"#6db5d1","#244b80"),"#d6ecf2",4);
      c.save();c.translate(w*.66,h*.43);c.rotate(-.25);c.beginPath();c.ellipse(0,0,150,38,0,0,Math.PI*2);c.strokeStyle="#e9c98d";c.lineWidth=8;c.stroke();c.restore();
      for(let i=0;i<4;i++){ellipse(c,w*(.15+i*.17),h*(.22+(i%2)*.07),4,4,"#fff4c8",null);}
      drawPerson(c,w*.27,h*.83,1.02,time,"scientist","explain",false);
      text(c,"SPACE RESEARCH",w*.67,h*.72,17,"#f8f2dd");
    }else if(kind==="history"){
      drawPerson(c,w*.28,h*.83,1.02,time,"explorer","explain",false);
      // stone arch and banners
      rounded(c,w*.49,h*.27,w*.37,h*.4,12,"#bd966b","#765a43",5);
      rounded(c,w*.58,h*.39,w*.19,h*.28,65,"#614c43","#765a43",4);
      line(c,w*.51,h*.27,w*.68,h*.13,"#8c5c45",8);
      text(c,"HISTORICAL ERA",w*.69,h*.74,16,"#604733");
    }else if(kind==="nature"){
      drawPerson(c,w*.25,h*.83,.98,time,"explorer","walk",false);
      // foreground plant / animal silhouette
      line(c,w*.69,h*.68,w*.69,h*.38,"#4f7957",7);
      for(let i=0;i<5;i++){c.save();c.translate(w*.69,h*(.43+i*.035));c.rotate((i-2)*.4);ellipse(c,0,0,24,10,"#4b9a67","#356e52",2);c.restore();}
      ellipse(c,w*.76,h*.63,34,22,"#d7a36e","#4b5360",3);
      ellipse(c,w*.86,h*.59,17,17,"#d7a36e","#4b5360",3);
      text(c,"FIELD EXPLORATION",w*.69,h*.76,15,"#315b4b");
    }else if(kind==="city"){
      drawPerson(c,w*.24,h*.83,.98,time,"explorer","explain",false);
      for(let i=0;i<4;i++){const x=w*(.48+i*.11);rounded(c,x,h*(.38+(i%2)*.09),w*.09,h*.29,4,["#8daebd","#c5a47d","#7e9aa9"][i%3],"#526e7e",2);for(let j=0;j<3;j++)rounded(c,x+7,h*.43+j*26,9,13,"#f4e5b7",null);}
      text(c,"CITY OVERVIEW",w*.69,h*.76,15,"#294b61");
    }else if(kind==="factory"){
      drawPerson(c,w*.23,h*.83,1.02,time,"worker","work",false);
      drawMachine(c,w*.48,h*.51,w*.43,h*.24,time,"conveyor");
      drawPerson(c,w*.82,h*.83,.82,time,"worker","explain",true);
      if(/chip|processor|semiconductor|wafer|चिप|प्रोसेसर/.test(topic))drawChip(c,w*.68,h*.43,time);
      else if(/screen|display|oled|स्क्रीन|डिस्प्ले/.test(topic))rounded(c,w*.59,h*.3,w*.18,h*.29,12,"#7ccbd3","#29445a",5);
      else if(/phone|mobile|smartphone|फोन|मोबाइल/.test(topic))drawPhone(c,w*.7,h*.38,.75,time,/assembly|assemble|असेंबली/.test(topic));
      text(c,"PRODUCTION FLOOR",w*.68,h*.76,15,"#294b61");
    }else{
      drawPerson(c,w*.24,h*.83,1.02,time,"scientist","explain",false);
      // lab bench, glassware and animated experiment
      rounded(c,w*.43,h*.58,w*.49,h*.12,8,"#a77b5d","#4e5960",4);
      rounded(c,w*.57,h*.29,w*.12,h*.25,12,"rgba(255,255,255,.65)","#47778b",3);
      c.fillStyle="#55b9bd";c.fillRect(w*.59,h*.44,w*.08,h*.085);
      line(c,w*.63,h*.29,w*.63,h*.21,"#47778b",4);
      ellipse(c,w*.63,h*.2,13,7,"#dff6f1","#47778b",2);
      for(let i=0;i<5;i++){ellipse(c,w*(.73+i*.025),h*(.42+Math.sin(time*2+i)*.025),3,3,"#d7a94f",null);}
      if(/dna|डीएनए/.test(topic)){
        for(let i=0;i<12;i++){const yy=h*.25+i*h*.025,xx=w*.77+Math.sin(i*.6+time*1.3)*w*.07;ellipse(c,xx,yy,4,4,"#4d9eb4",null);ellipse(c,w*.77-(xx-w*.77),yy,4,4,"#d7a45e",null);line(c,xx,yy,w*.77-(xx-w*.77),yy,"#91aeb7",2);}
      }else if(/brain|दिमाग|neuron|न्यूरॉन/.test(topic)){
        ellipse(c,w*.78,h*.37,49,40,"#dca7a4","#6f555a",3);
        for(let i=0;i<8;i++)line(c,w*.78,h*.37,w*(.67+i*.03),h*(.22+(i%3)*.035),"#a66c75",3);
      }else drawChip(c,w*.77,h*.37,time);
      text(c,"RESEARCH LAB",w*.68,h*.76,15,"#294b61");
    }
    c.restore();
    // Foreground scene number marker; existing studio overlay adds title and channel label.
    rounded(c,w*.07,h*.79,w*.86,h*.055,12,"rgba(255,255,255,.84)","rgba(42,67,84,.2)",1);
    const step=scene.on_screen_text||("STEP "+(index+1)+" · "+(scene.visual_type||"EXPLAIN"));
    text(c,step,w*.5,h*.825,13,"#29445b");
  }
  window.TrendRadarCartoonEngine={draw:drawScene};
})();