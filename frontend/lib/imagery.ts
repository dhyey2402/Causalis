import type { CityData, Point } from "./types";
import { lonLatToXY } from "./city";

type Tile = {key:string; z:number; x:number; y:number; start:Point; end:Point};
type Ready = Tile & {image:ImageBitmap};
type Meta = {template:string; key:string; min:number; max:number; credits:string};

async function metadata(signal:AbortSignal):Promise<Meta> {
  const cfg=await fetch("./api/map-config",{signal,cache:"no-store"});
  if (!cfg.ok) throw Error("Start the local API server to use imagery.");
  const key=(await cfg.json()).publicKey;
  if (!key) throw Error("Add MAPTILER_PUBLIC_KEY to .env and restart the server.");
  const url=new URL("https://api.maptiler.com/tiles/satellite-v2/tiles.json");
  url.searchParams.set("key",key);
  const response=await fetch(url,{signal});
  if (!response.ok) throw Error("Check the MapTiler key and allowed origin.");
  const m=await response.json();
  return {template:m.tiles[0],key,min:m.minzoom??0,max:m.maxzoom??18,
    credits:String(m.attribution||"© MapTiler").replace(/<[^>]*>/g,"").replaceAll("&copy;","©")};
}

// Keep tile coordinates in the same local projection as roads. This lets a
// previous zoom level stay geographically registered during a new request.
export class Imagery {
  private cache=new Map<string,Ready>();
  private active=new Map<string,AbortController>();
  private wanted=new Map<string,Tile>();
  private failed=new Set<string>();
  private closed=false;
  private zoom=0;
  private meta?:Meta;
  private frame=0;
  private config=new AbortController();
  private timer=0;

  constructor(private city:CityData,private redraw:()=>void,private status:(s:string)=>void,
    private fallback:(s:string)=>void) {}

  async start() {
    const timer=window.setTimeout(()=>this.config.abort(),10000);
    try {
      this.meta=await metadata(this.config.signal);
      if(!this.closed)this.redraw();
    } catch(e) {
      if(!this.closed)this.fallback(e instanceof Error && /^(Add |Check |Start )/.test(e.message)?
        e.message:"Imagery service unavailable. Check connection.");
    } finally {clearTimeout(timer)}
  }
  get credits(){return this.meta?.credits}
  stop(){
    this.closed=true;this.config.abort();clearTimeout(this.timer);cancelAnimationFrame(this.frame);
    this.active.forEach(c=>c.abort());this.cache.forEach(t=>t.image.close());this.cache.clear();
  }

  update(center:Point,scale:number,w:number,h:number) {
    if(!this.meta||this.closed)return;
    const xy=(a:number,b:number)=>lonLatToXY(this.city,a,b);
    const [x0,y0]=xy(0,0),[x1,y1]=xy(1,1);
    const dx=(x1-x0)*scale,dy=(y0-y1)*scale;
    const lon=(center[0]-x0)*scale/dx,lat=(y0-center[1])*scale/dy;
    const rad=Math.PI/180;
    const z=this.zoom=Math.max(this.meta.min,Math.min(this.meta.max,Math.round(Math.log2(360*dx/256))));
    const n=2**z,tx=(a:number)=>Math.floor((a+180)*n/360);
    const ty=(a:number)=>Math.floor((1-Math.asinh(Math.tan(a*rad))/Math.PI)*n/2);
    const corner=(i:number,j:number)=>xy(360*i/n-180,Math.atan(Math.sinh(Math.PI*(1-2*j/n)))/rad);
    const tiles:Tile[]=[];
    const l=tx(lon-w/2/dx),r=tx(lon+w/2/dx),t=ty(lat+h/2/dy),b=ty(lat-h/2/dy);
    if(Math.abs(lat)>84 || (r-l+1)*(b-t+1)>180){this.status("Zoom in to see imagery.");return}
    for(let x=l;x<=r;x++)for(let y=t;y<=b;y++){
      const key=z+"/"+x+"/"+y;
      tiles.push({key,z,x,y,start:corner(x,y),end:corner(x+1,y+1)});
      const hit=this.cache.get(key);
      if(hit){this.cache.delete(key);this.cache.set(key,hit)}
    }
    const distance=(v:Tile)=>Math.hypot(v.x-(l+r)/2,v.y-(t+b)/2);
    tiles.sort((a,b)=>distance(a)-distance(b));
    this.wanted=new Map(tiles.map(v=>[v.key,v]));
    this.failed.clear();
    for(const [k,c] of this.active)if(!this.wanted.has(k)){c.abort();this.active.delete(k)}
    // Throttle instead of restarting a debounce timer throughout a drag.
    if(!this.timer)this.timer=window.setTimeout(()=>{this.timer=0;this.pump()},55);
  }

  private pump(){
    if(this.closed)return;
    let missing=0;
    for(const tile of this.wanted.values()){
      if(this.cache.has(tile.key))continue;
      missing++;
      if(this.active.size>=8 || this.active.has(tile.key)||this.failed.has(tile.key))continue;
      const controller=new AbortController();
      this.active.set(tile.key,controller);
      void this.fetchTile(tile,controller);
    }
    if(missing && !this.active.size && !this.cache.size)this.fallback("Imagery unavailable. Check your connection or key.");
    else this.status(!missing?"":this.active.size?"Loading imagery…":"Some tiles unavailable · pan to retry");
  }

  private async fetchTile(tile:Tile,c:AbortController){
    const timer=window.setTimeout(()=>c.abort(),10000);
    try{
      const m=this.meta!;
      const u=new URL(m.template.replace("{z}",String(tile.z)).replace("{x}",String(tile.x)).replace("{y}",String(tile.y)));
      if(u.origin!=="https://api.maptiler.com")throw Error();
      u.searchParams.set("key",m.key);
      const response=await fetch(u,{signal:c.signal});
      if(!response.ok)throw Error();
      const image=await createImageBitmap(await response.blob());
      if(this.closed || this.active.get(tile.key)!==c){image.close();return}
      this.cache.set(tile.key,{...tile,image});
      while(this.cache.size>Math.max(96,this.wanted.size)){
        const old=Array.from(this.cache.keys()).find(k=>!this.wanted.has(k));
        if(!old)break;
        this.cache.get(old)?.image.close();this.cache.delete(old);
      }
      if(!this.frame)this.frame=requestAnimationFrame(()=>{this.frame=0;this.redraw()});
    }catch{if(this.active.get(tile.key)===c)this.failed.add(tile.key)}
    finally{
      clearTimeout(timer);
      if(this.active.get(tile.key)===c){this.active.delete(tile.key);this.pump()}
    }
  }

  draw(ctx:CanvasRenderingContext2D,ox:number,oy:number,s:number,w:number,h:number){
    const distance=(t:Tile)=>Math.abs(t.z-this.zoom);
    const dpr=ctx.getTransform().a;
    const snap=(a:number)=>Math.round(a*dpr)/dpr;
    for(const tile of Array.from(this.cache.values()).sort((a,b)=>distance(b)-distance(a))){
      const x=snap(ox+tile.start[0]*s),y=snap(oy+tile.start[1]*s);
      const right=snap(ox+tile.end[0]*s),bottom=snap(oy+tile.end[1]*s);
      if(right<0||bottom<0||x>w||y>h)continue;
      ctx.drawImage(tile.image,x,y,right-x,bottom-y);
    }
  }
}
