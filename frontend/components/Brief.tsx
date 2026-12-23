import {duration} from "../lib/duration";
import type {CitywideReport} from "../lib/types";
import {formatIstTime} from "../lib/city";
export default function Brief({r}:{r:CitywideReport}){
 const c=r.config,t=r.traffic_evidence,roads=r.resolved_selection;
 const n=(v:number|null|undefined,d=2)=>v==null?"—":v.toFixed(d);
 const max=Math.max(1,...r.strategies.map(s=>s.metrics.peak_queued?.mean??0));
 return <article id="brief">
 <p><strong>CAUSALIS　 /　 AHMEDABAD</strong>　　 SIMULATION BRIEF　·　PLANNING PILOT<br/><span style={{fontSize:"8.5pt",color:"#3f625c"}}>Urban Decision Intelligence &amp; Traffic Simulation Platform</span></p>
 <h1>{roads.link_names.join(" / ")} · {roads.resolved_direction}</h1>
 <p>{c.closure_date}　 {c.start_time_ist}–{r.resolved_window.end_time_ist}　 /　 {c.duration_min} minutes　 /　 {n(roads.length_km)} km</p>
 <h2>Simulated outcomes · {c.od_counts?.length?"Imported departures (unverified)":"Synthetic demand"}</h2>
 {r.exposure && <p><strong>Baseline use · {r.exposure.users_by_seed.join(" / ")} unique trips per run during closure hours.</strong> {r.exposure.message} {r.exposure.guided_trials===0?"No eligible managed diversion.":""}</p>}
 <table><thead><tr>{["Plan","Elapsed/start","Matched","Completed","Unfinished","Peak queue","Hospital"].map(x=><th key={x}>{x}</th>)}</tr></thead>
 <tbody>{r.strategies.map(s=>{const m=s.metrics,p=s.probes.during_closure.hospital;return <tr key={s.id}><td>{s.label}</td><td>{duration(m.elapsed_per_start_min?.mean)}</td><td>{duration(m.common_mean_min?.mean)}</td><td>{n(m.completed_trips?.mean,0)}</td><td>{n(m.unfinished_trips?.mean,0)}</td><td>{n(m.peak_queued?.mean,0)}</td><td>{p.reachable?duration(p.travel_min):"Unreachable"}</td></tr>})}</tbody></table>
 <p>Elapsed time counts all trips through cutoff. Matched means cover journeys completed in all three plans. Network figures are averages over {c.replications} run(s). Hospital trips use the first run.</p>
 <h2>Peak queue · vehicles</h2>
 {r.strategies.map((s,i)=><div key={s.id} style={{display:"flex",alignItems:"center",gap:12,marginBottom:8}}><span style={{width:"36%"}}>{s.label}</span><div style={{flex:1}}><div style={{borderTop:"10px solid "+["#066653","#b85220","#21608a"][i],width:100*(s.metrics.peak_queued?.mean??0)/max+"%"}}/></div>{n(s.metrics.peak_queued?.mean,0)}</div>)}
 <h2>Hospital access from {r.od_endpoints?.origin?.name||"the selected origin"}</h2>
 {r.strategies.map(s=>{const p=s.probes.during_closure,h=p.hospital;return <div key={s.id}>{s.label} · {formatIstTime(c.start_time_ist,p.minute-c.warmup_min)} IST · {h.hospital_name||"Hospital"} · {h.reachable?duration(h.travel_min):"Unreachable"}</div>})}
 <p>These are modeled road journeys. Ambulance dispatch, clinical care and bed availability are outside this comparison.</p>
 <h2>Inputs and limitations</h2>
 <p>{t.provider} · {t.data_classification} · {t.coverage?.matched_links_count??0} matched links · {t.observation_time_ist||"No provider timestamp"}<br/>Demand {c.demand_scale}× · Rain {c.rain_mm_h} mm/h · Seed {c.seed} · Compliance {c.managed_compliance} · Signal shift {c.managed_signal_shift}</p>
 <p>Driver choices are modeled. Imported counts, if any, are unverified. Check local restrictions and compare estimates with field observations before operational use.</p>
 <hr/><p>{r.id}　 /　 {r.dataset_version}　 /　 {r.computed_at_ist}<br/>Road data © OpenStreetMap contributors, ODbL · 2016 AMC boundary, DataMeet</p>
 </article>
}
