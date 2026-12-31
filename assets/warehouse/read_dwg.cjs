// Stream selected model-space lines to build.py. No drawing or intermediate file is written.
const fs = require("node:fs");
const path = require("node:path");
const { LibreDwg, Dwg_File_Type } = require(path.resolve(process.argv[2], "lib/index.js"));
const layers = ["A-N-MUR-EXT", "A-E-MUR-EXT", "A-N-MUR-INT", "A-N-STRUCTURE",
                "33 Poutre", "34 Plywood", "A-N-FEN-EXT", "37 Protection"];
(async () => {
  console.log = console.warn; // keep stdout machine readable
  const api = await LibreDwg.create(path.resolve(process.argv[2], "wasm"));
  const raw = api.dwg_read_data(fs.readFileSync(process.argv[3]), Dwg_File_Type.DWG);
  const db = api.convert(raw);
  const lines = {};
  for (const layer of layers) {
    lines[layer] = db.entities.filter(x => x.layer === layer && x.type === "LINE")
      .map(x => [x.startPoint.x, x.startPoint.y, x.endPoint.x, x.endPoint.y].map(n => +n.toFixed(4)))
      .filter(([x,y,u,v]) => layer !== "33 Poutre" || Math.hypot(x-u,y-v) > 99);
  }
  process.stdout.write(JSON.stringify({units:db.header.INSUNITS,lines}));
  api.dwg_free(raw);
})().catch(err => { console.error(err); process.exitCode = 1; });
