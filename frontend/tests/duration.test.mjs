import test from "node:test";
import assert from "node:assert/strict";
import {duration} from "../lib/duration.ts";
test("durations, deltas and absent measurements",()=>{
 for(const [n,s] of [[11.66,"11m 40s"],[11.77,"11m 46s"],[11.9999,"12m 00s"],[0,"0s"],[null,"—"],[NaN,"—"],[0.0001,"<1s"],[-1.2,"−1m 12s"]])assert.equal(duration(n),s)
 assert.equal(duration(1.5,true),"+1m 30s")
})
