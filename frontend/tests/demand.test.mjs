import test from "node:test";
import assert from "node:assert/strict";
import {parseDemand} from "../lib/demand.ts";
const header="minute,origin,destination,count\n";
test("counts import and clear",()=>{
 assert.deepEqual(parseDemand(header+"0,n_1,n_2,2\r\n"),[[0,"n_1","n_2",2]]);
 assert.equal(parseDemand(""),undefined);
});
test("bad inputs are rejected",()=>{
 for(const s of ["a,b,c,d",header,header+"0,a,a,10",header+"1,a,b,-2",header+"0,a,b,1.5"])assert.throws(()=>parseDemand(s));
});
import {parseWeights} from "../lib/demand.ts";
test("relative activity weights",()=>{
 const h="node,home,activity\n";
 assert.deepEqual(parseWeights(h+"n_1,1,3.2"),[["n_1",1,3.2]]);
 for (const v of ["x,,1","x,1,NaN","x,2,5","x,1,1\nx,2,2"])assert.throws(()=>parseWeights(h+v));
})
