import type {Point, ReplayFrame} from "./types";

export function corridorState(frame:ReplayFrame|null, baseline:boolean) {
  if(baseline || frame?.phase==="recovery") return "open";
  if(!frame || frame.phase==="warmup") return "selected";
  return frame.closed_links.length ? "closed" : "open";
}

// Work in screen pixels. Punch the centre out of an isolated stroke so
// alpha never accumulates at adjoining segments or erases the basemap.
export function drawCorridor(ctx:CanvasRenderingContext2D, surface:HTMLCanvasElement,
  paths:Point[][], closed:boolean, zoom:number, dpr:number) {
  const path=new Path2D();
  const ends=new Map<string,{at:Point;degree:number}>();
  let left=Infinity,top=Infinity,right=-Infinity,bottom=-Infinity;
  for(const line of paths){
    if(line.length<2)continue;
    line.forEach(([x,y],i)=>{
      if(!i)path.moveTo(x,y);else path.lineTo(x,y);
      left=Math.min(x,left);top=Math.min(y,top);
      right=Math.max(x,right);bottom=Math.max(y,bottom);
    });
    for(const at of [line[0],line[line.length-1]]){
      const key=at.join("/");
      ends.set(key,{at,degree:(ends.get(key)?.degree??0)+1});
    }
  }
  const x=Math.max(0,Math.floor(left-24)),y=Math.max(0,Math.floor(top-24));
  const w=Math.min(ctx.canvas.width/dpr,Math.ceil(right+24))-x;
  const h=Math.min(ctx.canvas.height/dpr,Math.ceil(bottom+24))-y;
  if(w<=0||h<=0)return;
  const width=Math.min(24,9+zoom*1.25);
  const color=closed?"#bb1233":"#7021b9";
  const sw=Math.ceil(w*dpr),sh=Math.ceil(h*dpr);
  if(surface.width!==sw)surface.width=sw;
  if(surface.height!==sh)surface.height=sh;
  const c=surface.getContext("2d")!;
  c.save();
  c.clearRect(0,0,sw,sh);
  c.setTransform(dpr,0,0,dpr,-x*dpr,-y*dpr);
  c.lineJoin="round";c.lineCap="round";
  c.strokeStyle="rgba(255,255,255,.94)";c.lineWidth=width+7;c.stroke(path);
  c.lineWidth=width+4;c.strokeStyle=color;
  if(!closed){c.lineCap="butt";c.setLineDash([8,5])}
  c.stroke(path);c.setLineDash([]);c.lineCap="round";
  c.lineWidth=width;c.globalCompositeOperation="destination-out";c.stroke(path);
  c.globalCompositeOperation="source-over";
  c.strokeStyle=closed?"rgba(255,44,62,.38)":"rgba(155,65,245,.32)";
  c.stroke(path);
  if(closed){
    // Restrict diagonal stripes to the interior using a patterned stroke.
    const tile=document.createElement("canvas");
    tile.width=tile.height=12;
    const brush=tile.getContext("2d")!;
    brush.fillStyle="rgba(151,0,22,.85)";
    for(let i=0;i<12;i++)for(let j=0;j<12;j++)if((i+j)%12<4)brush.fillRect(i,j,1,1);
    c.globalCompositeOperation="source-over";
    c.strokeStyle=c.createPattern(tile,"repeat")!;c.stroke(path);
  }
  c.restore();
  ctx.save();
  ctx.drawImage(surface,x,y,sw/dpr,sh/dpr);
  if(closed){
    const placed:Point[]=[];
    for(const {at:[cx,cy],degree} of ends.values()){
      if(degree!==1 || placed.some(([a,b])=>Math.hypot(cx-a,cy-b)<22))continue;
      placed.push([cx,cy]);
      ctx.save();ctx.translate(cx,cy);
      ctx.fillStyle="#263039";ctx.strokeStyle="white";ctx.lineWidth=2;
      for(const post of [-9,6]){ctx.strokeRect(post,-2,3,12);ctx.fillRect(post,-2,3,12)}
      ctx.fillStyle="white";ctx.fillRect(-15,-9,30,15);
      ctx.lineWidth=1.5;ctx.strokeStyle="#491521";ctx.strokeRect(-14,-8,28,13);
      ctx.fillStyle="#d31534";
      for(const p of [-13,-4,5]){
        ctx.beginPath();ctx.moveTo(p,4);ctx.lineTo(p+4,-7);ctx.lineTo(p+8,-7);ctx.lineTo(p+4,4);ctx.fill();
      }
      ctx.restore();
    }
  }
  ctx.restore();
}
