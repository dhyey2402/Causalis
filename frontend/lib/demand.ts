export type CountRow = [number, string, string, number];

export function parseDemand(text: string): CountRow[] | undefined {
  if (!text.trim()) return undefined;
  const [header,...rows] = text.trim().split(/\r?\n/);
  if (header.trim() !== "minute,origin,destination,count" || !rows.length || rows.length > 2000)
    throw new Error("Use minute,origin,destination,count followed by 1 to 2000 rows.");
  return rows.map((line,i) => {
    const cols=line.split(",").map(x=>x.trim());
    const [minute,o,d,count]=cols;
    if(cols.length!==4 || !/^\d+$/.test(minute) || !o || !d || o===d || !/^\d+$/.test(count) || Number(count)<1)
      throw new Error("Invalid trip counts at line "+(i+2));
    return [Number(minute),o,d,Number(count)];
  });
}

export function parseWeights(text: string): [string, number, number][] | undefined {
  if (!text.trim()) return undefined;
  const [header,...rows] = text.trim().split(/\r?\n/);
  if (header.trim() !== "node,home,activity" || !rows.length || rows.length>5000)
    throw new Error("Use node,home,activity followed by 1 to 5000 rows.");
  const seen = new Set<string>();
  return rows.map((line,i)=>{
    const cells=line.split(",").map(x=>x.trim());
    const [id,a,b]=cells;
    if (cells.length!==3 || !id || seen.has(id) ||
        ![a,b].every(v=>/^(?:\d+\.?\d*|\.\d+)$/.test(v) && Number(v)<=4))
      throw new Error("Use a unique node and two weights from 0 to 4 on line "+(i+2));
    seen.add(id);
    return [id, Number(a), Number(b)];
  });
}
