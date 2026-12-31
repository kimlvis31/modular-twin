# Warehouse assets

[Compare A02, A03 and A05 in Isaac Sim RTX](renders/index.html). Each scene has an oblique overview, overhead plan, work area and aisle view at 1920 × 1280. The [A02](renders/A02.json), [A03](renders/A03.json) and [A05](renders/A05.json) manifests record input hashes and cameras.

Open the [WebGL preview](preview.html), select Lift cycle and press Play. The slider steps through individual frames. Drag to orbit, Shift-drag to pan and scroll to zoom. The preview uses geometry and keyframes shared with the generator. It does not load USD live or calculate contact forces.

![Shared models and dock areas](Showroom.png)

The showroom and the [fork insertion](Insertion.png) and [lift pose](Handling.png) references are CPU renders of USD transforms, geometry and materials. The RTX comparison above uses separate captures.

## Open in Isaac Sim

Choose File → Open and select a file below. Keep the relative paths to `library/` intact. If the viewport is empty, select the top-level prim in Stage and press F.

| File | Scene | Details |
|---|---|---|
| [Showroom.usda](Showroom.usda) | Shared assets | Overview camera, forks and pallet openings |
| [Handling.usda](Handling.usda) | Seven-second lift at 60 fps | Enter at frames 0–120, lift 120–190, hold 190–230, lower 230–300 and reverse 300–420. Both vehicle and pallet follow keyframes. |
| [Contact.usda](Contact.usda) | Same motion with an assumed 40 kg dynamic load | Only the vehicle and forks follow prescribed motion. Physics determines the cargo trajectory. Contact results remain unverified. |
| [Motion.usda](Motion.usda) | Five seconds at 60 fps, frames 0–300 | A worker walks 6 m while unloaded forks rise 1.04 m and return. Motion is keyframed. |
| [A03.usda](A03.usda) | 97.9 × 68.2 m cross-dock grid, 19 inbound and 21 outbound docks | Plan and DockView cameras, one load at inbound dock 6, a forklift and a simulated inspector |
| [A02.usda](A02.usda) | 175 × 103.6 m paper warehouse grid with 6,504 slots | Southeast exclusion zone, 4,648 static stacks and synthetic positions for 13,942 loads |
| [A05.usda](A05.usda) | Partial building model from DWG line segments | Plan and RackView cameras, 141 standard racks, 9 upper-only racks, a cart and a worker |

## Assembly specifications

- USD units are meters, +Z is up and +X is vehicle forward. Each of the [13 models](library/) has a default prim. The [catalog](catalog.json) records design dimensions, origins and source hashes. Paint and guards may extend slightly beyond those dimensions.
- The forklift visual envelope from ground level spans X −1.17 to 2.24, Y ±0.575 and Z 0 to 2.208 m. Fork centers are at Y ±0.245 and Z 0.075 m. The forks are 0.105 m wide and 0.048 m thick. The [pallet](library/Pallet.usda) openings span absolute Y 0.056 to 0.368 and Z 0.030 to 0.118 m. Align the pallet and forks in the same direction.
- Tag positions are (0.62, 0, 2.15) m at `Chassis/FrontTag` and (0.168, 0, 1.31) m at `Body/Tag`. Relative to the original centers at 0.75 and 0.90 m above ground, tag height offsets are 1.40 and 0.41 m.
- Transformable prims include `Chassis/Lift`, `SteerL/R` and `DriveL/R`. The vehicle and human models are kinematic. Load, braking, contact and gait dynamics remain unverified. Carrying static pallets physically requires rigid bodies and an inventory ownership transition.
- `PhysicsCollisionAPI` identifies colliders and `rf:occluder` identifies potential blockers. Some simplified geometry is shared. Materials specify displayColor and UsdPreviewSurface metallic and roughness values. Measured RF attenuation is unavailable.
- When referencing the full A03 scene in a worker, avoid duplicating `Vehicle_01`, `Inspector_01`, `Inventory`, `Sky` and `Sun`. The earlier small vehicle's collision width and cargo center can cause interference on this forklift.
- A03 library replay places the load center at vehicle X 1.69 m, the pallet base at Z 0.24 m and the lift displacement at 0.259 m. Pickup and unloading switch prescribed poses. Handling.usda shows a continuous seven-second cycle.
- **A03 route limits** include a 90 mm overlap between the forklift collision envelope and a synthetic wall at the first waiting position. The synthetic worker and forks overlap in samples at 30.8–31.5 s. Collision-free operation requires body-aware routes and yielding.

## Layout data and limitations

- [A02](tables/A02_cells.csv) and [A03](tables/A03_cells.csv) preserve all source cells and center coordinates. Dock numbering is assumed. Perimeter walls, door dimensions and vehicle and worker positions are synthetic. [A02 initial inventory](tables/A02_inventory.csv) preserves item counts and fills deeper slots first, up to three tiers. Stacks can mix items. Shipping access remains unverified.
- A05 uses simplified segments at least 0.2 m long from exterior walls, interior walls and windows in the lower-right DWG plan. The floor is a rectangle including the external border. Eleven beam-center columns and sixteen rows determine the rack layout. Nine upper racks are inferred from the location table's X=403. Overhead supports and vehicle clearance need confirmation.
- LibreDWG reported warning 64 (VALUEOUTOFBOUNDS). The [mapping](tables/A05_locations.csv) retains 2,292 codes with estimated coordinates. K-23-30 and K-23-40 share input XYZ values and are flagged as duplicates. All 22 codes in pick 33187 exist. Their physical locations in CAD remain unverified.

## Regeneration and sources

From the parent project directory, run `python -B modular-twin/assets/warehouse/build.py` with Python 3.12 or later. A05 conversion requires Node 22.12 or later and @mlightcad/libredwg-web 0.10.4 under `agents/warehouse-tools/libredwg-web`. Use `--dwg-tool` for another location. The `--grids-only` option omits A05 from the build, manifest and preview. Use the defaults to restore the full set. Regeneration can overwrite manual USD edits.

Models are original except for the building layouts and counts. [A02 WEPAStacks](../../../datasets/A02_WEPAStacks/README.md) and [A03 CROSSStacks](../../../datasets/A03_CROSSStacks/README.md) come from SLAPStack. Check redistribution terms for company data separately. A05 simplifies and transforms coordinates from Rodrigo Furlan de Assis's [footwear warehouse dataset v1](https://doi.org/10.17632/pf2w725pw3.1) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Added heights and motion are research assumptions.
