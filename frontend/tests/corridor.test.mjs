import test from "node:test";
import assert from "node:assert/strict";
import {corridorState} from "../lib/corridor.ts";
test("selection and warmup never imply an active restriction",()=>{
  assert.equal(corridorState(null,false),"selected");
  assert.equal(corridorState({phase:"warmup",closed_links:[]},false),"selected");
});
test("only a closed link in an intervention gets barricades",()=>{
  const f={phase:"closure",closed_links:["road"]};
  assert.equal(corridorState(f,false),"closed");
  assert.equal(corridorState(f,true),"open");
  assert.equal(corridorState({...f,closed_links:[]},false),"open");
  assert.equal(corridorState({...f,phase:"recovery"},false),"open");
});
