# FORMATOMANCER 3.0 implementation roadmap

This roadmap tracks the remaining work requested for FORMATOMANCER 3.0. A
checkbox means the stated implementation and acceptance evidence are complete;
existing partial features, passing focused tests, or planned work do not count
as completion. Work in dependency order, preserve existing preferences and
features, and update this file as stages are verified. Do not publish the
release until every required gate at the end passes.

## Implementation priority

The acceptance items below remain authoritative. Temporarily prioritize
repairing existing functionality over major new features, in this order:
1. Functional failures, GUI hangs, crashes and worker/resource lifecycle.
2. Unusable dialogs, tool-specific file routing and filesystem navigation.
3. Structural workspace layouts and accessible primary editing actions.
4. Incomplete or confusing existing editing workflows.
5. Cross-tool consistency, Settings and independent theme-effect ownership.
6. Visual refinement, measured performance and representative acceptance.
7. Remaining Atlas, optional 3D/offline extraction and release requirements.

The historical section numbers below do not change this priority. A partially
working feature or focused test result does not complete a stage.

For the current milestone, prioritize full-resolution Atlas processing over
additional detection heuristics or layout polish, while still addressing
critical usability defects. The remaining detection, cross-tool, workspace,
browser, shading, reconstruction, seam, LOD and optional 3D requirements
remain open below.

Shared tile-document milestone — **integrated in part, not full-resolution
Builder acceptance**: L/RGBA documents now store exact tile bytes in temporary
SQLite databases with immutable-byte LRU caches, atomic region edits,
disk-backed snapshots and reversible patches. Windowed layer-stack
compositing, Details permission masks, shading, directional lighting and
normal-map rendering can use these documents instead of full output buffers.
The document PNG exporter streams scanlines from a consistent disk-backed
snapshot and publishes atomically. Transparent RGB values are preserved by
storage and export; Atlas Details/shading continue to preserve source alpha.

Tile-document project saves use a version-2 ZIP container with validated
metadata and raw RGBA tile entries; existing version-1 JSON projects and
templates remain readable and the legacy Pillow save path remains available.
Saving, loading and exporting support cancellation and progress callbacks.
Loaded tiled projects own temporary storage and must be closed explicitly;
image decoding remains an explicit full-buffer compatibility boundary.
Workspace resolution and reconciliation understand tiled member projects,
while migration of legacy projects retains its strict version-1 contract.
Builder history uses a raw-payload byte budget and retains at most 128
disk-backed checkpoint and patch databases, bounding open SQLite handles.

The document paths admit 8192² image storage, patches, saving, reopening,
export and core shading/depth rendering. Rectangular/run-mask/contour Details
permission windows may opt into 8K dimensions only with bounded mask windows;
polygon rasterization retains its full-mask safety limit. This is not
permission to increase every Builder processing limit: material mapping,
reconstruction, brush/detection paths, encoded Details/shading resources,
linked transactions and several compatibility buffers still require broader
integration and acceptance. All other application requirements remain open
in the complete roadmap below.

Latest follow-up — **partial**: a bounded core PNG importer streams supported
non-interlaced 8-bit L, LA, RGB and RGBA files into tile documents, retaining
pixel samples and transparency but not image metadata. Unsupported formats are
rejected; this API is not connected to Builder import and does not change its
size limit. Resource-free shading layers can be materialized for 8K tile
documents, while embedded shading masks and depth maps retain their existing
pixel and project budgets. Tile-backed depth maps within those budgets can be
encoded without first materializing the full image.
A synthetic 8192² document workflow imported a PNG, edited across a tile
boundary, saved and reopened a v2 project, and exported PNG. A banded SHA-256
comparison checked all exported channels, including transparent RGB. The test
passed in 18.8 s with a sampled pipeline peak of 137 MiB; it did not exercise
Builder or representative texture assets.

Replacing an atlas now waits for pending explicit project saves rather than
silently cancelling them. Workspace autosave remains synchronous: an attempted
multi-file background publication was discarded after review identified
recovery consistency and concurrent-save risks. Focused importer, shading and
Builder/workspace tests passed 64, 90 and 117 tests respectively. The full
theme/settings regression suite passed 597 tests, including the three previously
failing effect-toggle cases. These results do not complete 4K feature acceptance,
enable 8K Builder editing, or qualify crash-safe multi-file publication. A
post-commit CodeQL attempt failed during Git diff with a timeout/SIGPIPE and
did not provide an analysis result.

Current integration follow-up — **partial, not Builder acceptance**:
document material mapping and linked-edge correction now have bounded,
cancellable tile-document paths. Material region work remains capped at four
million pixels and oversized atlas-fit preparation is rejected; linked-edge
correction has a separate sample-work limit. These core APIs do not by
themselves enable the corresponding 8K Builder workflows. Shading layer
materialization can produce tiled masks and depth maps, although serialized
PNG inputs still require a full Pillow decode. The Builder selects this path
for document-based shading renders. Ordinary project saves and non-workspace
autosaves now use serialized cancellable workers with progress reporting and
deferred close. Snapshot capture, workspace autosave and templates remain
synchronous. A manual or recovery save failure during close keeps the Builder
open and reports the error.

The implementing agents reported 204 passing material tests (including 22
new tests), 73 seam tests, 84 shading tests, and 85 storage and orphan-cleanup
tests. Orphan cleanup runs in a background thread after application startup.
It conservatively skips uncertain, locked, legacy, sidecar-bearing and Windows
files; it is not a general crash-cleanup guarantee. A later offscreen Atlas
regression run reported 978 passing tests and eight warnings in 249.29 s, including the
tiled shading and background-save tests. Separate focused save tests reported
13 passing.
The three theme regression cases have a mock-host initialization correction;
the complete theme suite has not been rerun. No representative
real-texture acceptance, full 4K/8K Builder performance characterization, or
complete 8K Builder workflow has been demonstrated in this follow-up.
The existing Builder size limit remains in place. Secret scanning found no
secrets. CodeQL checks failed during Git diff with a timeout and SIGPIPE; they
did not provide an analysis result.

An experimental 8K Builder integration was not retained: a synthetic PNG
import and material application succeeded, but shading editing failed before
save, reopen or export could be verified. Import took 6.68 s, with 54.5 MiB
peak Python-traced allocations and a 1.10 s maximum UI timer gap; these are not
process peak memory or responsiveness acceptance. Shading dimension limits,
safe document ownership and failure handling, unsupported operations, and
end-to-end persistence and pixel accuracy remain blockers. The Builder's
existing size limit is unchanged.

Follow-up on that shading failure — **experimental, not public 8K support**:
Builder shading edits now validate resource-free layers using tiled dimension
limits when the image is eligible for the tiled rendering path. Loading a v2
tiled project likewise validates its shading with tiled limits. Embedded mask
and depth-map budgets remain enforced; the UI depth hint now describes the
depth-map limit rather than all shading. A synthetic 8192² regression streamed
a PNG into a document, explicitly materialized a full Pillow image, and
temporarily bypassed the Builder size guard. It exercised the actual shading
controls, tiled preview, protected and transparent pixels, undo/redo, v2
project save/reopen, and PNG export; a banded SHA-256 comparison covered all
RGBA output bytes between preview, reopened preview, and export. The focused
test passed in 84.93 s; the broader shading, document, and background-save
run passed 62 tests, and Builder feature, material and importer tests passed
32. This is not a public import path or representative
texture acceptance. Builder import and project loading still reject 8K;
source and working images still require full Pillow buffers, and many editing
operations are not yet safe for 8K. Streaming import integration, material
editing, bounded document ownership and history, per-operation guards, and
crash-safe background workspace autosave remain open. The post-commit CodeQL
attempt timed out during Git diff and supplied no analysis result.

Public large-document import follow-up — **partial 8K Builder access, not
8K editing acceptance**: standard Open Atlas and image-drop actions now route
oversized PNGs through the existing strict streaming importer. The resulting
RGBA `TileDocument` remains disk-backed in Builder state, history, tiled v2
project/recovery saves, reopen, canvas and full-resolution PNG export. PNG
format, dimensions and decoding errors fail without replacing the current
atlas. Existing Pillow imports and panoramic legacy images retain their
previous limits and behavior. Exact snapshot identities now let history and
canvas checks recognize unchanged tile-document clones without rescanning
every tile; changed documents still take the byte-comparison path.

Large-document mode is deliberately guarded: the current canvas displays the
uncomposited source; pixel tools, detection, material application, Details,
Shading, depth, brush, seam, tiling and workspace editing are disabled with
tooltips/status text. Manual region metadata, its undo/redo history, standalone
background project/recovery save, reopen and export remain available. 8K
workspace membership is rejected because workspace recovery still publishes
multiple synchronous resources without a verified crash-safe transaction.
The synthetic 8192² normal-Open workflow passed in 39 seconds; a banded SHA-256
comparison found all exported RGBA bytes matched the source, including hidden
RGB under transparent alpha. It also checked metadata undo/redo, save, recovery
reopen and project reopen. This is not pixel-editing acceptance, a visual
rendering check, representative texture validation, or responsiveness/peak
memory acceptance. Material and shading are still core-capable in some tiled
paths but are not exposed in 8K Builder mode pending bounded background preview,
operation lifecycle and cancellation integration.

A subsequent Atlas regression run had 321 passes and one cancellation-test
failure: the test inspected the progress bar before Qt delivered queued worker
signals. The test now waits for those signals without dropping its assertions;
the background-save suite passed 13 tests and the affected test passed 20
consecutive isolated runs.

The synthetic 4096² Builder feature regression now compares every RGBA byte
of the rendered preview before autosave, after recovery and in the exported
PNG using banded SHA-256 digests. The focused test passed in 39.16 s, with a
sampled peak RSS of 651,920 KiB on Linux. This checks consistency, not an
independent rendering oracle or representative texture quality; it does not
complete 4K acceptance, 8K Builder editing, or background workspace autosave.

Recovery failures now remain pending after the autosave timer fires. Closing
retries the save and keeps the Builder open with an error if snapshot capture
or synchronous workspace recovery fails; failed or cancelled background
recovery is also retried. Cancelling a save during deferred close keeps the
Builder open, as does a pending material preview that prevents recovery.
Focused workspace, recovery, background-save and UI suites passed 200 tests.
Workspace autosave is still synchronous, and these
checks do not establish atomic multi-file publication or crash safety.
A 4097×4096 Builder import regression confirms rejection leaves the currently
open atlas, source image, and history intact. This guards the existing limit;
it does not enable 8K editing or complete full-resolution acceptance.

Material shading neutralization now uses bounded 512² NumPy windows and a
weighted/coverage histogram to retain the global median, rather than retaining
full-frame floating-point arrays. Full-resolution Pillow image and blur buffers
remain, and blur is not cancellable. Small RGB/RGBA masked and unmasked
comparisons match the previous full-image calculation; a synthetic 4096² test
checks the NumPy image-conversion bounds and selected pixels. Shading/material
core tests passed 218; Builder and shading/material UI tests passed 106,
including the existing synthetic 4K workflow. This is not a representative
texture evaluation or complete 4K/8K acceptance. Post-commit CodeQL failed
during Git diff with timeout/SIGPIPE and provided no analysis result.

Neutralization now checks cooperative cancellation between processing tiles and
Pillow blur operations; an individual blur remains non-interruptible. Material
workers translate this cancellation to their existing cancellation result and
discard partial work. Focused core material/shading tests passed 226 and
Builder/UI tests passed 106. This does not change the 4K working limit or
complete 4K/8K acceptance. Post-commit CodeQL timed out during Git diff and
provided no analysis result.

Region-mask run encoding now scans bounded 64-row bands in two passes: it
checks the global run limit before allocating run indices, then encodes spans
in the existing order. A synthetic 4096² mask regression checks conversion
band dimensions; smaller L/RGB/RGBA/palette masks check equivalence and limits.
Core, contour and material suites passed 227 tests. A combined Builder and
dialog run had 235 passes and one narrow-dialog layout failure; that test
passed in isolation, so the combined failure remains unresolved. This does not
raise Atlas limits, demonstrate 8K editing, or complete 4K acceptance.
CodeQL timed out during Git diff and supplied no analysis result.

Selected-region material rendering now builds the locked-region protection
mask for the selected window instead of the full atlas. Rectangle, polygon,
run-mask and contour protection match the former full-mask-then-crop result
in focused tests, including transparent pixels. A synthetic 4096² test
checks that a 20² selection uses a 20² protection mask; polygon rasterization
can still allocate a full locked-region mask, and the atlas result itself
remains full-sized. Atlas core, material, protection and Details UI suites
passed 291 tests. This is not complete 4K acceptance or 8K Builder editing.
CodeQL again timed out during Git diff without an analysis result.

Selected-region material rendering no longer rasterizes an extra polygon
mask before calling the material renderer, which already applies the same
binary region shape. Focused comparisons preserve previous output, including
protected and transparent pixels. The renderer and reconstruction still create
full-region shape masks. Drawing translated polygons directly into a window
was not adopted: a test with an out-of-bounds self-intersecting polygon
produced different pixels from cropping the full Pillow mask. Atlas core,
material, protection and UI suites passed 342 tests. This does not complete
4K acceptance or enable 8K Builder editing. CodeQL timed out during Git diff
and supplied no analysis result.

Builder integration now uses disk-backed checkpoints and one compact patch
database per large-image edit, including tight changed subrectangles rather
than a pair of databases per changed tile. A 128-document/patch history limit
also bounds file-descriptor use; pruning retains a replayable checkpoint.
Large project saves and autosaves use the tiled container, workspace member
IDs survive reconciliation, and full-size non-upscaled PNG export runs from
an independent tiled worker snapshot. Normal canvas refreshes and visible
zoom tiles read windows from the document rather than retaining a full Pillow
composite. Working/source images and transient material/complexion previews
still use Pillow compatibility buffers.
Panoramic dimensions beyond the tile-document axis limit and images carrying
ICC/EXIF metadata retain legacy paths, avoiding new restrictions or metadata loss.

A synthetic 4096² Builder workflow exercised full-image and local edits,
undo/redo, tiled autosave/reopen, protected-region/settings persistence, zoom and asynchronous
PNG export. It took 17.36 s and reached 500,660 KiB sampled process RSS.
The initial queued-event delay was 1.68 s: this is a functional integration
test, not responsiveness acceptance or proof of all major 4K operations.
No representative real-texture visual acceptance was performed. Builder
still rejects 8192² projects before full-image decoding; successful 8K
document workflows below must not be reported as 8K Builder support.

Measured synthetic document workflows (Linux, not Builder acceptance) used
two RGBA layers and an L mask, cross-tile edits, patch undo/redo, transactional
project/recovery saves, reopening and full-resolution PNG export. Every
exported channel was checked against the composited document using SHA-256
over scanline bands. At 4096², the edit, composite, save, reopen and export took
0.023, 0.720, 2.588, 0.687 and 0.751 s; at 8192² they took 0.016, 2.153,
7.425, 2.616 and 2.767 s. Sampled pipeline peaks were 191,220 and 218,980 KiB;
the independent Pillow PNG verifier increased sampled peaks to 228,468 and
448,960 KiB. RSS was sampled from `/proc/self/status` every 5 ms because
`ru_maxrss` could include an inherited launch high-water mark. Sampling can
miss shorter spikes. An additional 8K rerun was interrupted when its temporary
workspace disappeared; this does not supersede the earlier passing workflow.
These procedural textures do not establish representative visual quality,
GUI responsiveness or comprehensive 8K Builder support.
Per-document caches are bounded, not a single application-wide memory budget.
Orderly close, cancellation and error cleanup are covered; process-kill orphan
database cleanup and power-loss durability are not qualified. Builder
save/autosave still use synchronous compatibility paths; background export
does not establish background saving or responsive editing across every tool.
Shared application regressions passed MainWindow lifecycle (18), Alpha batch
scope (9), Converter (216, with three skips), Video layout (28) and GIF
undo/redo (16). Settings/theme checks passed 594 tests but retained three
effect-toggle failures for Ghost, Slime and Noodle; all three reproduced on
the pre-milestone commit, with no changes to theme/settings implementation or
assertions. An initial combined application run was interrupted after
stalling; these counts refer to completed individual reruns, not a clean
application-wide suite. The latest GitHub runtime-validation run required
action and had no jobs or failure logs; no packaged-build approval was requested.

Full-resolution Atlas foundation — **incomplete**: shared tile traversal now
supports cooperative cancellation; Details compositing, shading and depth
lighting/normal rendering use bounded working tiles, and material mask
preparation processes blocks. PNG export forwards cancellation into Details
and shading. Tile-equivalence tests cover feathering, blending, alpha and
protected pixels, but individual Pillow operations are not interruptible. The
Atlas canvas now creates a display-only preview capped at one million pixels
and maps that preview back to the original scene dimensions; editing and export
continue to use the full-resolution image.
On Linux, a synthetic 2048² Details render with a 1000² layer took 0.136 s
and peaked at 146,748 KiB process RSS; a 4096² core shading render took
1.053 s and peaked at 218,496 KiB. These are isolated measurements, not
end-to-end application or responsiveness acceptance. Sampler-only material
benchmarks took 4.09 s at 4096² and 15.19 s at 8192², with peak process RSS
of 64,580 and 64,888 KiB respectively; they did not render or retain a full
atlas. Focused material and shading suites passed 149 and 97 tests
respectively, while 37 existing Details UI tests passed. A synthetic Details
comparison was inspected; representative production assets were not.
CodeQL reported no alerts before the final material cancellation fix; the
post-commit scan timed out, so security validation of the final change remains
open.

The Atlas working limit now admits exactly 4096² pixels. A synthetic Builder
workflow imported a 4096² PNG, added a manual region, applied material,
undid/redid, saved and reopened the project, then asynchronously exported PNG;
inside/outside pixel values and alpha were read back exactly. This single basic
path took 4.64 s wall time and peaked at 584,532 KiB process RSS. It does not
establish all existing Atlas operations at 4K, representative-asset quality,
tile-boundary equivalence or production responsiveness. The 1-million-pixel
Details source and 4-million-pixel transform limits remain, and the global
Atlas limit still excludes 8192². Full-image working/composite buffers, masks,
transforms, neutralization, depth brushes, preview and project/recovery paths
still need broader memory-aware processing before 8K acceptance.

Same-size undo now stores reversible changed-region patches discovered in
256-pixel tiles and retains a current checkpoint; dimension-changing history
keeps full checkpoints at resize boundaries. Pruning promotes a replayable
checkpoint and counts patch payloads. This reduces retained image history for
localized same-size edits, but is not tiled atlas storage and does not bound
working/source buffers or all snapshot metadata. Full 4096² feature coverage
and the complete 8192² import/edit/preview/apply/undo/save/reopen/export
workflow, including memory, responsiveness and pixel-accuracy measurements,
remain open. Do not treat the basic 4K path as full-resolution acceptance.
Synthetic canvas-only probes displayed 4096² and 8192² inputs with 672,400
and 829,921 preview pixels in 0.111 s and 0.420 s respectively; process peak
RSS reached 198.9 MiB and 596.5 MiB. These include the full-resolution source
image and Qt runtime, and are not editing-workflow measurements. The complete
Atlas-focused test selection passed 772 tests after the limit/history changes.
The material async suite and preview/undo/recovery workflow selection also
passed. The earlier preview-readiness failure was not reproduced, but its
original exact failing test/command is not recorded, so its root cause remains
open.

Builder integration follow-up — **incomplete**: grid detection now reads its
image planes in cancellable tiles, and Details feather compositing uses
haloed tiles. Reconstruction previews additionally honor locked areas when
the candidate moves. Material preview cancellation now reaches Details and
shading compositing, and PNG export checks cancellation between encoded writes
before atomic publication. A moved, feathered candidate can still differ
from the final render at preview crop edges. Undo checkpoints are isolated
from later edits and use a size-dependent retention budget. Same-size image
history uses changed-region patches; resize boundaries retain full checkpoints,
and the history budget excludes working/source images and object overhead.
Project saves stream the embedded
PNG into the existing atomic JSON format, and reopening avoids an additional
full PNG buffer copy. Save-time PNG validation uses a temporary disk file;
project size limits and synchronous save behavior remain.
Material mapping retains RGB sample arrays instead of additional RGBA tiles,
while keeping RGBA resampling and the existing conservative memory estimate.
Its Builder worker fingerprints images in cancellable row bands. Wrapping-seam
correction now runs in a cancellable Builder worker with tiled edge blending
and stale-result checks. Its protection-mask build is not interruptible and
the worker still retains full-image snapshots and a full-size protection mask.

Focused checks included 93 detection tests, 115 Details/reconstruction tests,
59 workflow tests, 158 canvas/UI tests, 77 core tests, five project workflow
tests, 144 material tests, 106 seam/core checks and 14 export/material-preview tests;
these runs overlap.
A separate concurrent undo/recovery selection had 52 passes and one
preview-readiness failure after a fixed wait, so that run was not clean.
The post-commit CodeQL review of this follow-up reported no alerts.
The detection and history size tests used 3840×2160, not 4096². An isolated
15,980,006-pixel material core render took 3.72 s with 181,492 KiB peak
process RSS; it is not an end-to-end Builder measurement. Existing
1M/4M/16M limits remain, and detection still retains full-sized channel planes.
An experimental downsampled 4096² canvas took 529 ms to set up, delayed a
queued event by 529 ms, and reached 248 MiB peak process RSS. That experiment
was discarded because zoom detail was degraded without meeting responsiveness
acceptance; the original canvas remains. No rendered visual acceptance was
performed in this follow-up. Pillow
operations are only cooperatively cancellable. The complete 4096² import through
export workflow, full-resolution editing, responsiveness and peak-memory
acceptance, tile-boundary inspection on representative assets, and the 8192²
extension remain open. No pixel limit was raised.

Atlas preview and mask follow-up — **incomplete**: the canvas keeps the
coarse preview while incrementally loading visible 256-pixel full-resolution
tiles when zoomed in. The detail cache is capped at 16 MiB and coarse pixels
are clipped beneath detail tiles to preserve transparency. Rectangular and
run-mask regions use windowed protection masks during unshaded Details
compositing. Polygon regions use a full-mask fallback to retain exact raster
boundaries without regenerating the full polygon for every tile; shading also
retains full masks. These changes do not provide tiled atlas backing or
persistence. The preview retains a full composited Pillow source, its initial
creation is synchronous, and only 64 prioritized visible tiles are displayed.

Synthetic canvas-only 4096² and 8192² probes measured setup times of 116 ms
and 426 ms, queued-event delays of 115 ms and 425 ms, and peak RSS of
207,720 KiB and 601,696 KiB. These are not Builder editing workflows, and
the delays do not establish responsiveness acceptance. A synthetic zoomed
tile boundary showed no visible seam; no representative real texture was
inspected. An Atlas-focused selection passed 778 tests before the follow-up
fixes. Under concurrent test load, a material-preview test read the preview
after a fixed 150 ms wait before it was ready. The test now waits for the
debounce timer and workers to settle and retains its pixel and history
assertions. The exact test behind the earlier failure was not recorded, so
this does not establish that the earlier failure is resolved. After the fix,
concurrent material, Builder/UI, and Details/shading UI groups passed 56,
154, and 61 tests respectively; a separate core regression selection passed
322 tests. The complete `tests/*atlas*.py` selection passed 805 tests after
the follow-up fixes. CodeQL reported no alerts for the committed changes.

The 8192² limit remains in place. Complete 4K and 8K workflows, full-size
Details and transforms, tiled compositing and persistence, linked-atlas memory,
recovery under load, representative visual inspection, exact export validation
and end-to-end memory and responsiveness acceptance remain open.

Atlas milestone — partial: opaque grid scoring now uses bounded batches and
requires broad line coverage; candidate confidence compares mask overlap
across sensitivity settings. Selection review offers one-pixel expansion and
contraction on images up to one million pixels. A synthetic low-contrast grid
was visually inspected before and after detection; 261 core, UI and end-to-end
tests passed on Linux. These do not establish recognition of real materials
or representative production assets. Full-resolution 4K/8K selection and
mapping, real-asset acceptance, semantic detection and general automatic
contour fitting remain open; existing working limits still apply.
The separate two-image material tool now persists cover, contain and stretch
fits; synthetic before/after linked-region renders were inspected, and 261
mapping, dialog, Atlas UI and end-to-end tests passed on Linux. Contain does
not yet support rotation, offset or bend. These tests overlap the run above.

Full-resolution follow-up — partial: grid and seed detection now check
cancellation during bounded batches; selection expansion and contraction use
bounded row chunks with cooperative cancellation. Material mapping checks
cancellation during sampling and between processing stages, and permits a
2048²-pixel region subject to an estimated memory budget. Focused tests cover
these changes and the existing protection and geometry behavior. A native 2K
Poly Haven CC0 wood texture was mapped over a 2K region with shading and alpha
preserved; measured peak RSS was 200,164 KiB on Linux. This does not establish
full 4K/8K support: the 16-million-pixel atlas/seed cap, region and mesh work
limits and full-image preview buffers remained at that checkpoint. Cancellation
is cooperative and cannot interrupt individual Pillow
operations. Real-world multi-category visual acceptance remains open.
An offscreen Builder workflow using native 2K Poly Haven wood and pine-bark
textures also verified preview, apply, undo and redo with synthetic varied alpha,
a polygon and a locked area; peak RSS was 445 MiB including test arrays.
Seed selection on both textures produced valid results at some settings; the
pine texture exceeded the existing 8,192-run cap at broader settings.

Advanced Atlas follow-up — partial: Builder material preview and Apply now use
background workers with progress, cooperative cancellation, stale-result
checks and transactional undo. Mapping samples bounded blocks; native 4K UHD
(3840×2160) wood and bark mapping was measured at 232 MiB peak RSS on Linux.
The 16-million-pixel atlas/seed cap still excludes 4096² and 8K, and full-image
buffers and mesh limits remain. Opaque-grid detection adds a conservative
soft-boundary fallback for full-length, relatively flat color plateaus;
alpha-aware texture and boundary evidence reduces hidden-RGB contamination in
seed suggestions. The separate linked-edge dialog can optionally anchor an
unprotected edge to its protected partner. These are heuristics, not semantic
recognition or general contour fitting; conflicting links and partial strength
can leave seams unmatched. Detection of fully textured grids, representative
character/creature/armor/vegetation workflows, 4096²/8K processing, automatic
orientation and broad real-asset visual acceptance remain open.
Core checks on native 2K wood, bark, denim, dirt and metal used irregular masks,
varied alpha and protected pixels. A before/after contact sheet was visually
inspected for four manually drawn planar replacements on a 2K composite made
from real texture crops. The metal and dirt results were very dark and the
curved denim did not follow the bend; this is not Builder Smart Apply or
production-atlas acceptance. On Linux, 195 UI tests passed and one failed due
to a test mocking error; that test passed separately after correction.

Material-lighting compensation follow-up — partial: Material Mapping now has
an opt-in bounded pass that attenuates broad illumination in the imported
texture before fitting. A mask localizes the core operation; alpha and
unselected/protected atlas pixels remain unchanged. The Builder exposes the
option in preview/apply and persists it in project, recovery, history, and
material presets. This is a texture-space illusion, not actual model
deformation, relighting, or material recognition. The combined Linux/offscreen
material, shading, preset, tooltip, core, reconstruction and workflow
selection passed 409 tests (eight existing Pillow deprecation warnings);
following an autosave review fix, the Builder UI and tooltip subset passed
another 75 tests. A synthetic rendered comparison verifies changed
lighting and exact alpha; representative real-asset visual quality remains
unverified. The prior milestone remains partial: general opaque/material
segmentation, production contour fitting, intelligent wrapping, full
4K-square/8K support, and broader rendered acceptance are still open.

Guided surface reconstruction — partial: the Details workflow can import and
fit a user reference to a selected region, retain its contour/protection mask,
sample neighboring opaque pixels (including unclassified context while
excluding locked pixels), and adapt color, contrast, lighting and grain. It
offers a before/after preview with cancel or apply, then stores the accepted
result as an editable Details layer in existing project, undo/redo and
autosave paths. A valid active silhouette mesh can conform the layer; invalid
mapping falls back to a fitted layer. This is texture-based visual
compensation, not model deformation. Feathered Details now fade at layer
bounds instead of leaving a hard edge. The focused reconstruction and Details
regressions passed (88 tests, three existing Pillow deprecation warnings);
the earlier broader focused Atlas selection passed 196 tests before this
renderer follow-up. A real 240×320 electronics-on-wood photograph was used
through Builder import, preview and apply with a neighboring wood crop, and
the rendered before/after was inspected. The softened replacement remained
visibly distinct in this simple fixture, so this is not evidence of broadly
natural reconstruction or representative multi-category acceptance.
Material-aware segmentation and confidence ranking, production contour
fitting, continuity across varied patterns, seam concealment/material
transitions, automatic fitting/wrapping controls, and integrated depth and
relighting reconstruction remain open. Details source layers remain limited
to 1,000,000 pixels, Details rendering to 4,000,000 pixels and atlas
processing to 16,000,000 pixels; cancellable, memory-aware 4K-square/8K
processing and varied real-asset visual acceptance are not delivered.

#### Surface-reconstruction follow-up — partial

The adaptive Details matcher now applies its lighting gradient in layer-local
coordinates, avoiding atlas-position-dependent shifts, and contrast scaling
preserves the matched RGB channel means instead of moving the reference toward
neutral gray. Reconstruction preview is a selected-region view with debounced
controls for reference scale, rotation, horizontal/vertical anchoring, color
and undertone, contrast, lighting, grain, and contour feather. It rerenders
only the bounded candidate region on top of the current composite; Apply
flushes pending adjustments, while Cancel leaves the layer stack and history
unchanged. The base image remains untouched and accepted settings remain in
the editable Details layer/project history. Default fitting is conservative:
color matching starts enabled, while contrast, lighting, and grain require
artist adjustment after preview. This is texture-space compensation only.

An offscreen workflow was exercised on a real 240×320 electronics-on-wood
photo and a 550×368 mountain/vegetation photo, each with an irregular repair
mask and a reference crop from the same photograph. The zoomed before/after
reviews showed that defaults avoid the strong warm cast from earlier
high-strength lighting/grain matching, and rotation/anchor/match adjustments
are previewable; however, the wood replacement still has visible pattern
discontinuity and the terrain replacement is not accepted as a seamless
repair. These are workflow and failure-discovery checks, **not successful
visual acceptance**. Reference selection/alignment and pattern continuity
still need substantial improvement and representative multi-category
acceptance. Material segmentation/confidence, production wrapping and contour
recognition, seam concealment, integrated depth/shadow/relighting, and
cancellable memory-aware 4K/8K processing remain open at their existing
limits. The focused Atlas core, UI, workflow, and tooltip selection passed
691 tests on Linux/offscreen (eight existing Pillow deprecation warnings).

#### Context-aligned reference sampling — partial

Reference reconstruction now scores bounded scale/anchor crops against
adjacent opaque, unprotected surface pixels and selects the best pattern
continuation before the reference is stored in its existing masked, editable
Details layer. The search uses downsampled candidates and falls back to the
previous centered fit when no candidate improves the edge score. Final sampling
uses a bounded destination transform rather than allocating a full scaled
reference, including for extreme aspect ratios. On generated directional-wood
and terrain fixtures, measured boundary RGB MAE improved for wood from 21.53
to 18.40 (14.5%) and for terrain from 15.21 to 5.48 (64.0%); a synthetic
before/after contact sheet was visually reviewed. The reconstruction, Details
UI, and end-to-end suites passed 94 tests on Linux/offscreen (three pre-existing
Pillow deprecation warnings). These are synthetic metrics and visuals, not a
re-review of the earlier real-photo examples or successful production
acceptance. The prior wood and terrain failure reports remain unresolved for
representative assets. Directional synthesis, material
segmentation/confidence, intelligent contour/wrapping and seam handling,
integrated depth/shadow/relighting, and cancellable memory-aware 4K/8K
processing remain open; the existing pixel limits are unchanged.

#### Direction-aware material selection — partial

The existing seed-based material selector now compares an alpha-aware local
gradient structure tensor in addition to its color, texture, alpha, and
optional neighbor-gradient criteria. Reliable direction contributes to the
existing heuristic candidate confidence; low-energy areas do not force a
direction match. The existing Material candidate workflow enables texture and
direction matching by default. Local feature fields are computed once and
reused across the three sensitivity candidates. Tensor preparation uses
cancellable haloed tiles, ignores invisible RGB, and retains exact run-mask
coordinates and original alpha.

On a synthetic pair of touching, equal-color perpendicular stripe patterns,
the previous color/texture selection leaked into the second material; the
direction-aware selection separated the surfaces. The rendered mask was
visually inspected, and automated tests compare features across tile
boundaries, verify hidden-RGB independence, cancellation, alpha, confidence,
and shared feature preparation. The seed and dialog suites passed 90 tests on
Linux/offscreen. Isolated tensor preparation was also run on 4096² and 8192²
synthetic arrays, taking 1.56 s / 175,036 KiB peak RSS and 5.80 s / 521,632
KiB respectively; these are process-level measurements for that helper only,
not full-resolution selection, preview, export, or application acceptance.

The existing 1M Details, 4M render, 16M Atlas/seed and run limits remain.
Material direction is a local heuristic, not semantic segmentation; weak or
isotropic texture, irregular contours and visually similar materials remain
unresolved. Full-resolution 4K/8K workflows, memory budgets, progressive
previews, representative real character, clothing, wood, brick, vegetation
and terrain acceptance, synthesis, wrapping, geometry compensation and
advanced relighting all remain open. No existing roadmap gates are complete
on the strength of the synthetic checks above.

Reconstructed PNG export now renders an immutable snapshot in a worker and
publishes through the existing atomic output path. Cancel or closing the
Builder prevents publication when cancellation wins the publication race;
rendering and PNG encoding themselves are not interruptible. The implementing
agent reports 211 Atlas/export tests and a further nine focused tests passed
before the final material-selection default adjustment, followed by direct
execution of the two adjusted selection regressions. This is not a full-suite
or 4K/8K export acceptance run. Export still retains full-image snapshots and
intermediates and the existing pixel and memory limits remain.
The post-commit CodeQL run for `89b2aa5` timed out and was cancelled; it was
not retried. Security analysis of the final change therefore remains open.

## Verified starting point

### Real-world correction audit — 2026-12-27

The packaged Windows observations reopen **acceptance**, not permission to
remove existing capabilities. Historical checked items below describe their
recorded implementation/limited test scope only. Track four separate states:
implemented, partially implemented, functionally verified (name the complete
workflow and platform), and visually verified (name populated content, size,
font, theme and scale). No historical test count establishes the latter two
for current application behavior.

#### Further manual-test reconciliation

The latest Windows report supersedes earlier acceptance assumptions. Status
means **implemented**, **partial**, **functionally verified**,
**visually verified**, **regressed**, or **not yet implemented**; a focused
test or existing control alone does not establish a completed workflow.
Preserve all existing requirements and use the owning sections below:

- **Stage 2 / additional cross-tool requirements — regressed or unverified:**
  investigate Painter mouse delivery, theme overlays, coordinate transforms,
  active/locked/visible zones, mask coverage and exported alpha using actual
  pointer interactions. Audit every brush/shape/gradient/selection and
  clipboard, recovery, history and exact PS2-style alpha. Improve clear tool,
  source, zone, target-alpha and overlay-opacity identification and
  Original/Mask/Alpha/Result previews without hiding existing controls.
- **Stage 2 / detection and Atlas refinement — regressed or unverified:**
  empty/failed detection must preserve every existing region and relationship;
  review candidates before adding, merging or explicitly replacing them.
  Complete existing alpha islands, opaque/perceptual/material segmentation,
  multiscale/color/brightness/gradient edges and gutters, guided selection,
  editable masks/contours/splits/merges/feathering, confidence and previews.
  Validate varied real assets; rectangular bounds are not region masks and
  raster-based suggestions do not establish semantic UV recognition.
- **Stage 2 / Atlas workflow — partial:** reorganize the existing source,
  regions, materials, mapping, character, details, shading, seams, assets and
  export controls around a prominent interactive canvas. Retain all character,
  clothing, environmental, lighting/depth, linked seam/workspace and LOD
  requirements. Texture appearance cannot alter actual 3D geometry.
- **Stage 6 / shared browser — regressed or unverified:** inspect actual
  asynchronous image/video thumbnails, folder icons, grid geometry and stale
  requests. Keep full filenames accessible, selection stable, filtering and
  navigation usable, error states clear and native picker available.
- **Stage 6 / Alpha Fixer and Converter — unverified:** clearly distinguish
  selected items from the full processing queue, show affected counts and
  output/overwrite implications, verify actual file bytes after batch undo,
  and reconcile preview with output across alpha overlays, histogram,
  RGB bleed and absolute/delta adjustment. Retain recipes and protections.
- **Stage 1 and Stage 2 / Video and GIF — unverified:** verify pixels actually
  displayed while seeking and playing real media, not merely frame counters.
  Keep preview, transport and timeline visible together; retain editing,
  audio, recovery and export and audit populated GIF frame workflows.
- **Stages 3–5 — regressed or unverified:** investigate theme-switch latency,
  event-loop blocking, stale effects/timers and overlay input interception;
  retain independent Off/Theme/Custom controls, settings, and all three
  context-appropriate cycling tooltip modes.
- **Stages 6–8 — unverified:** audit all six drop destinations including Atlas
  and unsaved state, cross-tool handoffs, real pixel/file results, populated
  screenshots, scale 1/1.5/2, themes, focus, recovery and repeated lifecycle
  across packaged folder/onefile builds. Physical mixed-DPI hardware remains
  unverified. Keep the historical Qt teardown and intermittent Ubuntu
  onefile startup issues open; do not weaken assertions or extend timeouts
  to conceal failures.

#### Incremental correction evidence

- **Painter first-use redesign — partial, Linux/offscreen evidence:** drawing
  tools have labeled, visibly selected controls and persistent tool, zone,
  alpha and output/protection guidance. New zones are selected, visible,
  output-enabled and unprotected; saved protection remains respected and is
  available in advanced zone controls. Polygon completion/cancellation and
  blocked-edit messages are clearer. A uniform-color Sobel precision defect
  that prevented Fill was corrected; blocked edge fills preserve undo/redo.
  Real-window pointer tests exercise freehand, shapes, polygon, fill, eraser,
  restore, gradients and transform with saved PNG alpha checks. Populated
  1280×720 dark and 800×600 light screenshots were inspected at scale 1;
  compact scrolling remains. Windows pointer behavior, other scales/themes,
  exhaustive tools and full visual acceptance remain open.
  Painter and queue-layout regressions passed (675 tests). A combined
  Painter, queue-layout and core run produced 1,298 passes and
  21 failures in core source-inspection assertions outside this repair.
  Tooltip inventory separately failed on an unnamed Atlas line-edit tool
  button; neither result establishes full-suite or cross-tool acceptance.

- **Atlas import and material workflow — partial, Linux/offscreen evidence:**
  added a primary Import menu for material, detail, reference alpha, detail
  mask, shading depth and offline assets, with prerequisite messages. The
  material workspace now puts import, preview, cancel and apply before its
  advanced controls. Material imports and material drops load the existing
  editing workflow and add a thumbnail-bearing asset to the existing offline
  library; dropping onto an open atlas asks whether to import material or
  replace the atlas. Opening another atlas now confirms before discarding
  current work. A selected catalog asset can be used even if inspector filters
  previously hid it; empty file/catalog views explain filters, supported
  extensions and filesystem/native-dialog alternatives. Batch replacement
  now decodes supported formats using the shared image loader, including a real
  TIM file that Pillow alone cannot identify. A new default inspector size
  addresses clipped primary material controls without overriding a saved
  splitter preference.
  `QT_QPA_PLATFORM=offscreen python -m pytest -q
  tests/test_texture_atlas_ui.py tests/test_texture_atlas_material_mapping_ui.py
  tests/test_shared_asset_browser.py tests/test_shared_asset_browser_integrations.py
  tests/test_texture_atlas_workflows_e2e.py tests/test_texture_atlas_asset_library.py
  tests/test_alpha_atlas_tooltips.py tests/test_texture_atlas_workspace.py`
  passed 271 tests. New coverage uses a canvas pointer gesture, a TGA material,
  preview/cancel/apply, undo/redo and PNG pixel readback, plus TIM replacement
  and drag/drop. Synthetic populated standalone workspace screenshots were
  inspected at 1280×720 dark, 1920×1080 light and 2560×1440 dark, and dark at
  simulated 1.5×/2× (1280×720 logical); these are not native Windows or
  physical mixed-DPI acceptance. An offscreen main-window capture was limited
  by its 800-pixel virtual screen. The exact reported Windows empty-browser
  cause remains unconfirmed. Detail/reference/mask/depth imports do not yet
  automatically populate a project-scoped library; adding an atlas to an
  existing linked workspace, a unified project/region/layer browser, direct
  region-targeted drops, and full workspace redesign remain open. Keep all
  advanced Atlas and optional 3D requirements and release gates open.

At `b42b831`, attempt 2 of
[Windows build 52096122694](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52096122694)
passed both package jobs and native Qt jobs at scales 1, 1.5 and 2. Attempt 2
of [fresh-machine validation 52096122750](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52096122750)
passed all six Windows, Ubuntu and macOS folder/onefile jobs. These are
hosted checks, not proof of the remaining manual editing and visual acceptance.
At `22768d5`, attempt 2 of Windows build
[52099879616](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52099879616)
passed all five jobs (folder/onefile plus native Qt at 1×, 1.5×, and 2×), and
fresh-machine validation
[52099879609](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52099879609)
passed all six Windows, Ubuntu, and macOS folder/onefile jobs. These hosted
results predate the current HD-selection changes and do not validate them.

- **Regression follow-up — partial:** the Alpha tooltip inventory now checks
  the previously omitted browser control in all modes and Off (26 inventory
  and 58 tooltip-style tests passed). The GIF-builder fixture now supplies and
  verifies Settings; two preview-queue tests explicitly handle and assert the
  existing unsaved-changes confirmation. The preview-queue module passed 158
  tests and 13 related GIF tests passed; the earlier modal-blocked runs timed
  out before these corrections. Full-suite and native Windows acceptance are
  still outstanding.

- **Painter low-intensity repair — partial:** a 1% opacity / 1% flow brush dab
  previously rounded to zero mask coverage. A non-erasing dab now retains the
  minimum nonzero soft coverage. Two Linux offscreen real-pointer cases, with
  effects off/on at 125% zoom, verified mask coverage, composite pixels, and
  saved PNG alpha read-back. This is one reproducible zero-coverage cause,
  not proof that it explains the Windows report; other tools and physical DPI
  remain unverified. A post-fix combined run had two test-assertion failures;
  after correcting the new test, only the focused two cases were rerun.
- **Atlas review — partial:** reviewed candidates now show the canonical
  mask on the canvas, distinguish bounding-box-only results, and cap mask
  previews at four million pixels. Six focused tests passed (41 deselected),
  including mask pixels and preview lifecycle. Larger masks and the broader
  detection and editing acceptance remain open.
- **Atlas opaque detection — partial:** explicitly enabled border-seeded
  detection now runs before the existing flat-background detector, which
  remains a fallback. Partially transparent pixels above the alpha threshold
  remain candidate foreground. Sixty-five core tests passed with three
  deselected; those three passed separately. Enclosed background-colored holes
  differ between the methods; neither detects semantic body parts.
- **Video timeline — partial:** transport seeks, playback and rewind follow the
  playhead into view. Fourteen workspace tests passed; the audio-sync, timing
  and layout run passed 48 and skipped eight. Native Windows and real-world
  accessibility/visual acceptance remain open.
- **Shared browser — partial:** large directory entries render in batches,
  retaining logical selection, and video thumbnail/preview decoding is bounded
  and cancellable. Forty focused browser tests passed, including a
  generated video, cancellation and progressive-selection cases. An earlier intermediate
  run crashed before the signal-lifetime fix; a combined run was stopped at
  180 seconds without identifying the stalled test. Existing video metadata
  probing is separately bounded but not yet cancellable and may access network
  protocols. Drag behavior, Windows visual and large-folder acceptance remain
  open.
- **Theme/lifecycle — unresolved:** a combined run completed 163 tests but
  timed out at 180 seconds; lifecycle-only completed six cases before a
  75-second timeout, and the plateau test alone timed out at 40 seconds.
  At 15 seconds its main thread was in `QApplication.setStyleSheet()`.
  This does not establish a deadlock or explain the previously observed native
  crash. No timeout or lifecycle assertions were relaxed.

- **Painter — partial:** uniform-image loading had hidden zone highlights;
  they now default to visible. Canvas coordinate rounding and outside-image
  hits were corrected. Real-window mouse tests reproduced invisible paint,
  but not zero coverage after a valid canvas hit: mask and copy worked. The
  reported zero-coverage root cause therefore remains unverified. Fourteen
  focused tests passed after correcting a new test's overlay-intercepted
  endpoint; an earlier full Painter run had 414 passes and that one failure
  and was not rerun in full. Windows and physical DPI behavior remain open.
- **Atlas detection — partial:** empty detection retains existing work,
  reviewed additions are the default, and explicit replacement requires
  confirmation and is blocked for workspace-bound regions. Atlas drops accept
  one image with replacement confirmation. Five focused tooltip and
  detection/undo cases passed. Opaque detection quality, candidate merging,
  full workflows and representative asset coverage are not complete.
- **Alpha batch — partial:** processing explicitly selects all or selected
  files and confirms scope, outputs and overwrite risk. Focused tests
  reproduced six queued/three selected processing all six before this change,
  and verified both scopes and byte-identical in-place undo, including stopped
  batches: 102 passed. Separate outputs have no batch undo and are identified
  as such.
- **Shared browser — partial:** visible grid thumbnails, sizing, stale
  asynchronous results and folder-icon caching were corrected. Twenty browser
  tests and eight integration tests passed. A UI-components run recorded 326
  passes, five skips and a MainWindow GIF-builder test failure: its stub lacks
  `_settings`, which the unchanged loader accesses. A preview-queue run timed
  out after 40 seconds; its completed count is unknown. No browser screenshot
  or Windows visual acceptance was captured, and video thumbnails and
  large-folder behavior remain open.
- **Video and GIF — partial:** Video preview and timeline no longer scroll
  away with the inspector. Linux offscreen tests verified visible generated
  MP4 playback and seeking and cached public MKV seek pixels (3 passed);
  workspace/layout tests passed 41, and an earlier related run passed 138 with
  one skip. A later combined run stalled and was stopped. GIF timing now
  follows actual selection; rendered-pixel and interaction tests passed 227
  with one native-drag skip. Windows, audible output and full media workflows
  remain unverified.
- **Theme/effects and drops — partial:** modal Settings no longer reactivates
  paused main-window effects and additional drip/hold cleanup is performed.
  Atlas-tab drops use the Atlas loader. Twenty-four focused cases and three
  isolated lifecycle cases passed offscreen. A full theme test file crashed in
  native Qt at `_apply_theme`; isolated passes do not resolve that regression.
- **Known test gap:** `test_alpha_adjuster_registered_controls_keep_complete_mode_variants`
  fails on the existing Alpha `asset_browser_controls` registration omitted
  from its expected-key set. The Atlas tooltip inventory and detection cases
  passed separately. Do not treat filtered runs as full-suite acceptance.

At `91906d3`, attempt 2 of
[Windows build 52089171200](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52089171200)
passed both package jobs and all three native-DPI jobs, and attempt 2 of
[fresh-machine validation 52089171183](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52089171183)
passed all six Windows, Ubuntu and macOS folder/onefile jobs. These results
do not establish the manual workflows described above. Later documentation
commit `b02d45c` runs
[52089493918](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52089493918)
and
[52089493936](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52089493936)
require action and are not validation results.

Use these existing sections as the requirement owners, rather than creating
competing implementations or redundant feature lists:

| Existing owner | Reopened real-world acceptance / remaining work |
| --- | --- |
| Stage 1: stability/performance | Diagnose the approximately 464-second/11,591-frame Windows import stall across probe, indexing, thumbnails, decoder and initial preview; cancellable nonblocking import, bounded resources, seeking/playback/timeline synchronization and mixed/large clip collections. Investigate Qt teardown separately; do not increase budgets or weaken assertions as a repair. |
| Stage 2: Atlas and expanded workflow requirements | Reorganize existing inspectors into Regions/Selection, Material Mapping, Character/Skin, Clothing/Fabric, Details/Retouching, Shading/Depth, Seams/Tiling, Asset Library and Workspace/Export contexts without adding redundant tabs. Reopen dialog accessibility, prerequisite enablement, repeat-preview communication, opaque-region detection, stale status and preview/apply distinction. |
| Stage 2: Atlas refinement | Preserve skin-tone/complexion, anatomy/templates, reference reconstruction, garment replacement, all material-specific shading/depth/lighting, environmental equivalents, wrapping, Details brushes, segmentation confidence, assets/presets, cross-atlas seams/LOD and engine export requirements. Recoloring is not surface reconstruction; image-space depth is not mesh modification. Landmarks, folds, meshes, brush sources/cursors, masks/protection, comparison and context actions need populated on-canvas acceptance. Core workflows remain usable without a model. |
| Stage 2: additional cross-tool requirements | Reopen Painter first-use importing and tool/canvas drops, zone readability and expansion, brush/selection/mask/gradient/clipboard workflows, focus/state contrast, canvas-only mode, shortcuts, undo/recovery and exact saved pixels. Preserve existing Alpha transfer, Converter recipes, reviewed matches/collisions, GIF frames/timing/transforms/projects and Video editing/extraction/export engines. Independently audit populated GIF ordering, multi-selection, insert/duplicate/remove, timing/playback, preview, export and large-project shutdown. |
| Stage 6: shared browser and workspace consistency | A browser must show child directories even with zero supported files. Verify drives/home/parent/back/forward, breadcrumbs/address, folder activation, recents/favorites/per-tool folders, all views/search/sort/filter/multi-select, metadata/corrupt/inaccessible states, preview/comparison and bounded cancellable background work. Retain native dialogs. Reopen Alpha/Converter queue, source/output, long-path, preview, batch progress/cancel and effective-format/filename summaries; improve the existing reviewed Alpha Transfer workflow rather than replacing it. |
| Stages 3–5: effects, Settings and tooltips | Retain theme identity, Off/Theme/Custom precedence, disabled-effect persistence and independent owners. Finish Settings navigation/search/theme previews, global/per-tool density/fonts/icons/toolbars/layouts/shortcuts/resets/backups/accessibility; ensure effects never steal editing, dragging, file selection or keyboard focus. Preserve Normal/Beginner/No Filter cycling with current-state guidance. |
| Stages 6–8: integration and acceptance | Inventory every primary/secondary window, inspector, toolbar/menu/status/control and workflow across six tools. Validate lossless handoffs, meaningful per-tool History and safe recovery, consistent context-appropriate file/edit actions, remembered/resettable panels and no hidden primary controls. Preserve source identity/names, exact alpha/holes/UV/dimensions/protected independent masks and linked workspace integrity. |

- [ ] Complete the entire inventory and populated functional/visual acceptance,
  including 1280×720, 1920×1080, larger/compact workspaces, scales 1/1.5/2,
  supported font extremes, light/dark themes, resize/maximize/restore, and
  small/large collections. Verify actual edit/save/export/reopen results,
  not just widget construction or synthetic screenshots.
- [ ] Physical mixed-DPI multi-monitor behavior remains explicitly unverified.
- [ ] Preserve strict packaged FFmpeg/ffprobe checks and the successful hosted
  Windows/Ubuntu/macOS baseline at `efcd74e` (runs `52080731780` and
  `52080731790`, attempt 2). This does not explain the historical intermittent
  Ubuntu onefile startup timeout or validate later commits.
- [ ] Current base `274cb67` Windows build
  [52084469362](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52084469362)
  and fresh-machine run
  [52084469363](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52084469363)
  require owner action and contain zero jobs; there are no failure logs or
  current hosted validation results to inspect.

Incremental correction evidence will be recorded here with exact scope.
Unchecked items remain open even when one component is repaired.

- 2026-12-27 diagnostic baseline at `274cb67`: offscreen
  `tests/test_texture_atlas_workflows_e2e.py` completed **53 passed** in
  3.99 seconds, with three Pillow deprecation warnings and no native abort.
  The strict ordered History UX → GIF drag/layout → MainWindow lifecycle
  selection completed **98 passed, one skipped, one failed** in 58.61 seconds.
  The failure is the unchanged Linux resource-plateau assertion: sampled FDs
  dropped from 19 to 15 after the seventh cycle, rather than increasing;
  Python threads stayed at two and Qt pool threads at zero. A separate
  instrumented run of the same 15-cycle function passed with constant
  descriptor owners. These results do not identify the historical Qt abort,
  establish a full-suite pass, or justify relaxing the plateau assertion.
- 2026-12-27 independent GIF regression audit: animated-format, transform,
  undo/redo, timing, export-responsiveness, shutdown and PNG-export modules
  completed **149 passed, one failed** in 29.73 seconds. The unchanged
  `test_selected_frame_override_and_inheritance_with_multiple_selection`
  expected the second selected frame to retain 140 ms, but the current slider
  applied 320 ms to both selected frames. Its UI explicitly describes editing
  all selected frames; reconcile this behavioral/test contract before claiming
  complete GIF acceptance. No assertion was weakened or removed.
- [x] Correct shared-browser enumeration to retain child directories under
  file-extension filters, with folder activation and directory metadata
  distinct from selectable files. Preserve exact paths and native selection.
  The implementing agent reports **25 browser tests passed**.
- [x] Route Selective Alpha tool/tab drops to Painter rather than offering
  only Alpha Fixer/Converter. The implementing agent reports **seven focused
  routing tests passed**; a broader run emitted one failure and then hung
  before a traceback, so that run is incomplete.
- [x] Bound connected-color and linked-edge dialog content with scrolling,
  keep primary actions outside the scrolled content, add keyboard seed
  selection and update seam actions from actual prerequisites. The Atlas
  agent reports **120 passed, one deselected** across dialog, seam-protection,
  Builder UI/copy-dialog and tooltip tests. The deselected unrelated Alpha
  tooltip inventory case had failed on an unexpected `asset_browser_controls`
  registration; it remains open. Populated **synthetic** 640×480 dialogs were
  visually inspected: no horizontal scrollbar and primary buttons visible.
  These are geometry checks, not representative rendered-quality acceptance.
- [ ] Painter populated visual acceptance remains open: public cached
  `argb-32bpp_MipMaps-1.dds` loaded in offscreen Panda Dark at 1280×720 and
  Panda Light at 1920×1080, scale 1 with 13px font. Open Image and Save were
  immediately visible and the canvas was prominent, but active-zone controls,
  zone-table headers and inspector tabs were visibly squeezed/clipped.
  Screenshots were inspected, not accepted as a polished layout. The remaining
  screen/scale/font matrix, real painting/export acceptance and native Windows
  behavior must not be inferred from these captures.
- [x] Move Painter Open Image and Save into the primary canvas toolbar, provide
  concise first-use guidance, and route canvas drops through one supported-file
  loader with single-local-image validation and unsaved-painting confirmation.
  The Painter agent reports **397 tests passed before the final DDS extension
  adjustment**, then verified DDS readability and syntax separately; that
  count must not be presented as a final-state full regression.
  The added first-use workflow covers canvas-drop loading, painting alpha 64,
  cancelling a replacement without losing edits, and saving with comparison
  of every RGBA pixel. Follow-up geometry changes remove the empty Image
  header, reflow the active-zone card, compact inspector tabs and give table
  controls readable widths with horizontal scrolling instead of squeezing.
  New populated DDS captures at the same two sizes/themes were inspected:
  Open/Save/Clear All, active-zone editors and inspector tabs were legible;
  the table requires scrolling for later columns. Those captures exposed
  stale pre-load zone/alpha coverage text. Loading now immediately refreshes
  coverage after automatic zone detection; the implementing agent's focused
  DDS check reported Zone 1 Slate, alpha 255 and 49,738 pixels consistently,
  and the two-alpha fixture detected both zones. This final text refresh was
  functionally checked, not recaptured for visual acceptance. These captures
  do not complete all visual acceptance.
- [x] Move Video GUI importing to one dedicated worker: unknown frame-count
  fallback previously decoded the entire video through `count_frames()` on
  the GUI thread; initial frame decode also ran there. Import now prepares
  clips and the first preview off-thread, dispatches GUI mutation on completion,
  exposes cancellation and bounds the explicit FFmpeg frame scan. Thumbnail
  generation resizes already decoded frames; it was not established as the
  cause of the reported Windows stall.
  The implementing agent reports **four focused tests passed**, including an
  actual encoded, **generated** 11,591-frame / 463.64-second video and medium
  random seeks (3.19 seconds); this is a **32×24 FFmpeg test pattern**, not the
  user's real-world source or high-resolution performance acceptance. Another
  **six cancellation/lifecycle/stream/undo checks passed** (0.54 seconds);
  the async visual-browser dispatch test function passed when invoked directly,
  not as a pytest suite. Responsiveness/cancellation assertions passed, but
  independent elapsed-time measurements were not recorded.
- [ ] Video long-media acceptance remains partial: some underlying probe and
  decoder calls are not immediately interruptible. A broader export/
  responsiveness run emitted a failure near
  `test_reused_video_dialog_reopens_without_released_clip_rows[True-accept]`,
  then hung and was stopped before a traceback. The failing/hanging case is
  not established as caused by this change and remains unverified. The actual
  packaged Windows input, representative high-resolution mixed/many-clip
  collections, sustained playback and the preview/timeline layout matrix
  remain outstanding.
- [x] Remove temporary validation images, audio/media fixtures and test
  directories from the final repository tree; retained inspection files are
  outside the repository. Secret scanning of changed source/tests found no
  secrets. Review identified a same-region seam queue prerequisite gap:
  matching bounds must link opposite edges, not just distinct edges. The
  queue and immediate blend now share that invariant, with a focused regression
  reported passing (one test). Security and final committed-code verification
  remain pending.
- Change tracking: `e6a46e0` introduced the repair-priority reconciliation and
  initial browser/Painter/Atlas/Video edits. `72eeb7f` completed direct Painter
  tab routing and removed accidentally included iteration artifacts from the
  final tree. `91906d3` commits bounded Video importing, the self-link invariant,
  Painter geometry/coverage synchronization and focused regressions.
  Post-commit CodeQL reported **zero Python and Actions alerts** on `91906d3`;
  secret scans found no secrets and the source-only final diff passed
  `git diff 274cb67 --check`. Implementing agents' focused tests were accepted
  without parent reruns; the interrupted and failed selections above remain
  incomplete. No full-suite, native Windows or release acceptance is claimed.
- [x] Hosted checks for `91906d3` passed on attempt 2:
  [Windows build 52089171200](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52089171200)
  and
  [fresh-machine validation 52089171183](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52089171183)
  Windows folder/onefile and all three native-DPI jobs passed; all six
  fresh-machine platform/package jobs passed. These checks do not replace the
  newly reported real-world functional and visual acceptance above.

- [x] Converter compact-layout fix is present; its focused layout suite passed
  (45 tests).
- [x] Texture Atlas Builder has foundational core/UI implementation; its
  focused core/UI suites passed (16 tests). This does **not** establish the
  full feature set below.
- [x] Video Builder compact workspace was reflowed into a scrollable surface;
  project-header acceptance (24 cases) and Video layout acceptance (28 tests)
  passed.
- [x] GIF import re-entrancy coverage was corrected to exercise a queued event
  during import; all four project-I/O cases passed.
- [x] Editor-project acceptance passed (326 passed, 1 skipped).
- [x] A prior Windows build and DPI workflow (run 51435285663) passed before
  the latest Video/GIF changes. It is not current Windows validation.
- [ ] Whole-repository pytest is not complete. A current non-fail-fast run
  aborted natively around 60% after surfacing failures; an early `-x` run
  exposed a stale Alpha detector test patch, which was corrected. The next
  order-dependent failure was a 32px Video Builder white-point label clipping
  issue; after fixing it, the ordered predecessor sequence passed (339 tests).
  The full suite still needs rerunning to identify remaining failures and the
  native abort; no incomplete run counts as passing. The latest full run at
  `61e9543` segfaulted at 36% in
  `test_frame_grid_reflows_when_application_font_stylesheet_changes` at line
  113, after four earlier failures whose identities were not emitted before
  the process abort. This is the same unresolved GIF stylesheet-change crash;
  this full run predates the subsequent repeat-factor/orientation commits
  `d4ccc78` and `ef6740e`; no whole-suite pass has been obtained for current
  code.
  the target module and smaller predecessor sequences have passed, but the
  cumulative trigger remains unresolved. A fail-fast replay stopped earlier at
  `test_unknown_page_count_preserves_first_page_and_discloses_limit` after
  544 passes and 2,707 subtests; the test's worker emitted no `file_done`
  signal in that ordered run. The exact test, its 210-test Converter module,
  and the exact 548-test ordered prefix then passed (545 passed, 3 skipped,
  2,707 subtests). Treat the failure as intermittent, not resolved. A later faulthandler
  diagnostic collected 4,795 tests but was interrupted after 300 seconds
  without identifying the abort; its temporary files were removed. The
  300-second snapshot had 2,066 passed, two failed, and five skipped (43%),
  with the lifecycle plateau test active. The two GIF font-layout failures
  were reproduced with the application's inherited stylesheet and addressed as
  described below. The latest faulthandler run collected 4,853 tests and
  segfaulted at 35% in
  `test_frame_grid_reflows_when_application_font_stylesheet_changes`, at the
  first application stylesheet update. The exact test passed alone, its module
  passed (15 passed, 1 skipped), and ordered 23- and 101-test predecessor
  windows passed; a 501-test replay was stopped incomplete. The full suite
  remains unresolved.
  After deferring frame-grid relayout until Qt finishes style/font propagation,
  a 5,211-test faulthandler run passed the former 35% GIF crash point and
  advanced to 98%, but became non-responsive before producing a summary and
  was terminated after more than 19 minutes. It also exposed multiple test
  failures; this incomplete run is not a full-suite pass.
  A subsequent 5,213-test verbose faulthandler run segfaulted at the GIF
  stylesheet case around 35%, with 1,802 passes, three failures, and four
  skips before termination. The failures were the intermittent Converter
  `test_unknown_page_count_preserves_first_page_and_discloses_limit` and two
  No Filter tooltip-variant count checks. The Converter module passed alone
  (210 passed, three skipped), so its cumulative failure remains unresolved.
  Tooltip variant counts were corrected and the affected tooltip selection
  passed (122 tests, 68 subtests). A separate bounded theme/UI run timed out
  in `test_tool_root_geometry_across_builtin_themes_and_font_extremes` after
  showing eight failures; this is not evidence that it caused the earlier
  98% stall. Those eight tests were rerun with retained failure output:
  inaccurate tooltip expectations and stale incremental-GIF test fixtures
  were updated, and the settings stub gained the required `sync` method.
  The Video probe/export class then passed (60 passed, five skipped). Other
  bounded selections passed: Painter/safe-save/seed-region (328), Video
  precise-frame/audio (234 passed, one skipped), and Video timing/layout/
  undo/workspace/cancellation (83 passed, one skipped, seven subtests).
  None substitutes for a passing full suite or identifies the 98% stall. An
  initial collection-only attempt found 5,244 tests but stopped because the
  environment lacked `PyInstaller.compat`; after installing the already
  declared `requirements-dev.txt` dependency, collection completed for 5,246
  tests in 1.27 seconds. Collection did not execute tests or identify the
  historical hanging test/teardown.
  A bounded ordered suffix of 215 cases (Video preview/audio through XNB) ran
  with verbose identities and a 45-second repeating Python faulthandler dump;
  it completed in 10.91 seconds with 210 passed, four skipped, seven subtests
  passed, and one failure, without a thread dump or reproducing the stall.
  `test_video_workspace.py::test_compact_inspector_focus_is_not_clipped`
  failed at 87%: under a 32px application font, its focused audio slider mapped
  to y=4607 outside a 450x4280 splitter. It failed identically when rerun alone
  (0.38 seconds), a separate deterministic layout failure and not evidence of
  the cumulative hang. The focus reveal now expands the vertical workspace
  controls pane if its focused descendant still exceeds that pane after the
  inspector itself grows. The focused Video workspace/layout suites now pass
  (38 tests), including the compact-font case. Neither this bounded run nor
  collection identifies the historical hanging test/teardown.
  A further targeted check mapped the 98% collection neighborhood to late
  Video split/audio, TIFF import/timing, and Video layout/undo/workspace cases.
  The generated split audio/GIF cases passed (3 passed, 1 skipped), TIFF and
  timing passed (17), and the combined layout/undo/workspace/worker/XNB
  selection passed on verbose rerun (89 passed, 1 skipped, 7 subtests in
  8.10 seconds). An initial run of that combined selection hit its 120-second
  timeout after 68 progress markers, but no individual file reproduced it.
  The original active test remains unknown; these targeted reruns neither
  establish a full-suite pass nor attribute the historical stall.
- [ ] Resolve the order-dependent native abort without skipping tests. The
  saved core resolves through `pthread_kill -> raise -> abort -> Qt
  qt_assert`; its retained pytest evaluation context includes the active
  shortcut-layout case's `minimumSizeHint().height()` assertion, which failed
  at 44px versus a 46px hint in the captured run. The key-capture dialog now
  sizes from its natural content hint before screen fitting; the shortcut UX
  suite passes (19 tests). The exact case and the Settings module followed by
  it also pass in isolation, so this fixes the recorded clipping but does not
  prove it caused that native abort. The latest full run also exposed the
  separate GIF stylesheet-change segfault described above; its order-dependent
  trigger remains unidentified. This execution's pytest collection found
  4,853 tests, with the GIF stylesheet target at collection index 1,779. An
  isolated run of the immediately preceding `test_format_history_ux_regressions.py`
  module followed by `test_gif_builder_drag_regressions.py` passed (92 passed,
  1 skipped) with faulthandler enabled. That short sequence does not reproduce
  or explain the cumulative full-suite crash. A separate process-isolated
  229-test ordered selection (layout/UX predecessors plus the target, omitting
  temporary-directory fixtures) also passed without a crash under Python 3.12,
  PyQt 6.12.2 / Qt 6.12.0. On the `f5a8b33` snapshot, one process-isolated
  replay of the exact 1,780-test prefix segfaulted at the stylesheet-update
  target (collection position 1,780), while two subsequent exact-prefix
  replays passed. The target alone and the first 889 predecessors plus target
  passed; the second-half selection plus target timed out after 160 seconds.
  The crash is intermittent, the timeout is unresolved, and no trigger or root
  cause has been established. On current base `e47ff05`, the formerly crashing
  GIF stylesheet case passed alone (1), both implicated GIF layout modules
  passed together (24 passed, 1 skipped), and the previously intermittent
  unknown-page-count Converter case passed alone (1). These checks do not
  reproduce or resolve the cumulative full-suite crash/hang.
  At `6b90bfc`, an additional 1,869-test ordered prefix timed out after 180
  seconds before the GIF target, with three failures whose summaries were not
  emitted; the crash cause remains unknown. A fail-fast replay stopped after
  825 passes and 3 skips on an obsolete tooltip source-occurrence assertion,
  independent of the native abort. That assertion was replaced with behavioral
  coverage of all three tooltip modes and registration (2 focused tests
  passed); the complete ordered prefix has not been rerun. GIF module (15 passed, 1 skipped),
  Converter target (1 passed), and Linux lifecycle plateau (1 passed in
  18.04 seconds) again passed individually.
- 2026-12-25 follow-up: three fresh-process runs of the isolated GIF
  stylesheet/font regression each passed (1 test per process). This confirms
  only that the isolated target is currently non-reproducible; no cumulative
  suite was restarted and the historical native crash remains undiagnosed.
- 2026-12-25 targeted lifecycle follow-up: a single process ran the historical
  predecessor UX module, the GIF drag/layout regression module containing the
  stylesheet target, then the 15-cycle MainWindow/builder teardown regression:
  93 passed, one platform-dependent drag test skipped. A separate lifecycle-
  then-stylesheet sequence passed (2). These bounded sequences did not reproduce
  the crash and are not the historical 1,780-test prefix or proof of resolution.
- 2026-12-25 repeat: the predecessor UX module, GIF module and lifecycle stress
  again completed together (93 passed, one platform-dependent skip). This
  repeated bounded result still does not identify or rule out the cumulative
  native crash.
- 2026-12-25 free-interior Builder checkpoint: the bounded Atlas material,
  Builder UI, preset, Details, contour, and tooltip regression set passed
  (234 tests). The MainWindow/builder lifecycle module also passed (18 tests,
  61.35 seconds); neither result reproduces or diagnoses the cumulative 98%
  stall.
- 2026-12-25 cumulative diagnostic on `70afbe8`: after installing the declared
  test dependencies, `QT_QPA_PLATFORM=offscreen PYTHONFAULTHANDLER=1 python
  -m pytest -q` passed the former GIF crash point around 36%, emitted multiple
  failures (including the known intermittent TIFF page-count case), and
  stalled at 98% for over 20 minutes without a summary. The process remained
  unresponsive while waiting on a futex and was terminated; the active test and
  native stack were not captured. The TIFF case then passed alone, and
  `tests/test_converter.py` passed (210 passed, 3 skipped, 2,653 subtests).
  These results do not resolve the cumulative failure or establish a full-suite
  pass.
- [x] Repair GIF grid reflow on stylesheet changes and preserve separate
  font-change coverage. The frame-picker regression now exercises stylesheet
  changes that the application actually applies. GIF layout suites passed
  under both default and inherited application fonts/styles (39 passed, one
  skipped per run). This does not establish a full-suite pass.
- [x] Update obsolete GIF export source assertions for incremental encoding
  and preserve behavioral coverage: an export-worker test with a mock MP4
  encoder verifies closure before publication, and existing tests verify streamed GIF frames,
  timing, cancellation, and writer cleanup. The focused export cases passed
  (9 tests), the updated source contracts passed (2), and `test_core.py`
  passed (636 tests, 24 subtests). This does not resolve the native abort.
- [ ] CodeQL on committed code at `8b776af` reported zero alerts for Actions
  and Python. A scan after the later Builder change at `7d877e3` timed out;
  the tool instructed not to retry. The later attempt reported exhausted
  budget, started no scan, and again instructed not to retry. An implementation
  agent later reported a CodeQL invocation after `b9d361d` returned zero
  Python/Actions alerts, but the result did not identify the scanned commit or
  say whether uncommitted changes were included. It cannot certify the current
  code: `b4c6cc5` and later remain unverified. The required scan after
  `c4c8150` reported zero Actions/Python alerts. A follow-up scan after
  `508fbec` timed out and explicitly instructed not to rerun; this newest
  detector change is therefore unverified by CodeQL. A further scan after
  `ee1ba58` also timed out and explicitly instructed not to rerun; it returned
  no alert result and therefore does not validate that commit. Current
  `508fbec` includes later material changes and has no successful CodeQL
  result. A scan timed
  out after focused tests at prior HEAD `d0b2db9`, with Painter changes staged
  but not included. Respect the no-retry restriction.
  The implementing agent reported an initial zero-alert scan and a later
  timeout, without identifying the scanned commit or scope. The required
  post-commit scan for the Details change did not start because the tool's
  budget was exhausted and instructed not to retry. Current code therefore
  remains unverified by CodeQL. The final radial-preview scan after
  `1ad2eef` also timed out and explicitly instructed not to retry; it did not
  return an alert result.
- [ ] Current Windows validation, packaged executable verification, and
  whole-application acceptance remain outstanding. On latest code `508fbec`,
  [Windows build 51525115709](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/51525115709)
  and
  [fresh-machine validation 51525115719](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/51525115719)
  are `action_required` with zero jobs. The repository owner must open each
  link and choose GitHub's **Approve and run** action (if presented); neither
  approval nor a started workflow is yet recorded as a validation pass.
  At documentation-only commit `6b90bfc`, the later
  [Windows build 51525363393](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/51525363393)
  and
  [fresh-machine validation 51525363445](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/51525363445)
  also require action; they do not validate subsequent code changes.
  At code commit `9adf40f`,
  [Windows build 51528652462](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/51528652462)
  and
  [fresh-machine validation 51528652454](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/51528652454)
  likewise report `action_required`; owner approval, execution, and successful
  validation are still required.
  The later Windows build
  [51610690503](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/51610690503)
  and fresh-machine validation
  [51610690545](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/51610690545)
  at `e86a731` also require action; the latter had zero jobs. Neither validates
  the later Details changes.
  Current radial-preview commit `1ad2eef` has Windows build run
  [51717696998](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/51717696998)
  and fresh-machine run
  [51717697002](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/51717697002)
  in `action_required` with zero jobs; no workflow logs or validation results
  are available.
  Approval is not a passing result; the previous `51493960912` and
  `51493960854` runs were also action-required.
- [ ] For code commit `9550aa9`, the new
  [Windows build 52021887550](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52021887550)
  and
  [fresh-machine validation 52021887530](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52021887530)
  are `action_required` with zero jobs. The repository owner must approve and
  run both; neither is a validation pass.
- [x] Resolve ShellCheck SC2034 in `scripts/install_linux_deps.sh` by removing
  its unused color variable. `shellcheck` and `bash -n` both pass.
- [x] `src/version.py` centralizes version 3.0.0 and FORMATOMANCER display,
  internal, and legacy storage identifiers; primary UI/package surfaces use
  the new brand. Remaining surfaces, Windows metadata, and data migration are
  still incomplete.

## Fresh-machine regression follow-up

- [ ] Run
  [52051097406](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52051097406)
  at `564c118` failed all six jobs. All six logs and all 12 uploaded
  artifacts were inspected. Ubuntu and Windows folder and one-file jobs passed
  their build and offline generated-media checks, then failed public-manifest
  checks because the materializer returned missing source paths whenever
  downloads were disabled, without looking in the configured cache. The
  previous cache verification permitted downloads and did not test that
  offline branch. All 30 tracked cache files exist, and the 35 manifest
  references match their SHA-256 values. Materialization now checks the
  configured cache independently of download permission; corrupt cached
  files fail checksum verification and missing samples remain missing.
  New tests cover offline reuse, corrupt primary and companion files, missing
  files, and all 35 public references. The workflow now preflights every
  public fixture and checksum before building, and the exact preflight was
  locally verified to fail for missing or corrupt samples. Converter and
  packaged-verifier regression suites passed (274 passed, three skipped,
  2,697 subtests). A source-process self-test with downloads disabled passed
  all public manifest and group checks (sample limit six for aggregate
  checks), but this is not packaged or hosted proof. The earlier Ubuntu
  fourth-launch timeout did not recur in this run.
- [ ] Both macOS jobs failed during the build-time packaged capability audit,
  before the changed public-cache validation. The retained package's Homebrew
  FFmpeg 9.1 executables load `@rpath` libraries from the bundle root, where
  `libavcodec.63.dylib` and `libavutil.61.dylib` came from the PyQt wheel.
  The reported missing `_av_bsf_graph_alloc` and `_av_gain_map_params_alloc`
  symbols are absent from those packaged Qt libraries. This independent
  FFmpeg/Qt library collision remains open; a fix needs targeted native macOS
  execution and must preserve both Qt multimedia and FFmpeg functionality.
- [x] Runs
  [52037854413](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52037854413)
  and
  [52037854323](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52037854323)
  were on `b137ba1`. Windows folder and one-file packaging audits completed,
  but their online public-manifest checks failed on transient HTTP 503
  `Backend.max_conn reached` responses; this is a sample-host availability
  failure, not evidence of a packaged-runtime regression. The repository's
  tracked `.sample-cache` contains 30 fixtures covering all 35 references in
  the three public manifests, and every manifest SHA-256 matches. Hosted
  validation was configured to use that cache while requiring all manifest
  checks. The earlier local cache test used download-enabled materialization
  with network access mocked to fail, so it did not cover the disabled-download
  path. The correction and its limits are described above.
- [ ] The Ubuntu one-file packaged audit passed launches 1–3, then launch 4
  timed out at 75 seconds. The captured fourth launch logged `Starting
  FORMATOMANCER`, initialized Qt multimedia, and emitted PipeWire's missing
  `client.conf` warnings, but never logged `Main window shown`; launches 1–3
  each showed the window and exited with code 0. Capability and offline
  self-tests passed and all packaged resource checks were ready. The verifier
  owns its capture and result paths in `TemporaryFile` /
  `TemporaryDirectory` contexts and kills the launch process group on timeout.
  Converter shutdown requests worker stops and applies bounded waits; selected
  GIF frame files are kept only when a resumable journal references them.
  None of these findings identifies a worker leak, temporary-file leak, or
  extraction-path failure as the cause. Because the timeout occurs before the
  main-window marker and no relevant worker/temp activity is logged, the
  startup timeout remains unresolved pending a fresh hosted run.
- [x] The Painter named-input failure was caused by its test fixture sharing
  the persistent Alpha Painter slot-store path across tests: earlier tests can
  fill a slot, making the initial “Paste All Zones” disabled assertion fail.
  The fixture now uses a per-test slot store; the assertions remain strict.
  The preview/Painter, Converter layout, and MainWindow lifecycle regression
  suites passed together locally (234 tests), including the named-input and
  max-zoom tests.
- [x] The compact Converter workspace moves Advanced settings into the
  full-width compact workspace instead of extending focus-reveal margins. Its
  focused layout/focus/resize suite passed (58 tests). Hosted validation for
  this commit is not yet evidence.
- [ ] After targeted platform validation, rerun fresh-machine hosted validation
  and confirm the cached public-manifest checks and Converter/package jobs.
  The previously intermittent Ubuntu one-file startup timeout remains open.
- [ ] macOS FFmpeg/ffprobe symbol resolution remains a separate packaging
  investigation and is not addressed by the sample-cache or Converter layout
  changes.
- [x] Record the hosted baseline at `ffb49f7`: all five jobs in
  [Windows build 52071025649](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52071025649)
  passed, including both Windows package audits and native Qt acceptance at
  1×, 1.5×, and 2×. In
  [fresh-machine runtime run 52071025667](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52071025667),
  Windows folder/onefile and Ubuntu folder jobs passed. Together these are
  eight passing jobs; the run's Ubuntu onefile and two macOS jobs are separate
  failures, not part of that pass count.
- [ ] Ubuntu onefile diagnosis from run `52071025667`: offline checks, bundled
  capability validation, and the first repeated launch passed; launch 2 then
  timed out at 75 seconds after logging Qt multimedia initialization but
  before the then-existing `Main window shown` marker. This matches
  the previously observed intermittent pre-window startup hang, with a
  different launch index; inspected logs provide no evidence of leaked
  workers, temporary files, or extraction state. The timeout and all strict
  acceptance checks remain unchanged. New settings/window phase markers will
  localize the next occurrence. Startup now logs module loading, settings creation/completion,
  main-window creation/completion, and the show request so another occurrence
  can be distinguished without changing launch budgets.
- [ ] The same run's macOS folder and onefile logs report `_av_bsf_graph_alloc`
  and `_av_gain_map_params_alloc` missing-symbol errors. Inspection of the
  uploaded folder package confirms Homebrew FFmpeg 9.1 executables and Qt's
  FFmpeg 9.0.2 libraries occupy colliding bundle-root names, yielding an
  incompatible mixed dependency set. The collector now stages Homebrew's
  `libav*`, `libsw*`, and `libpostproc*` dylibs beside the FFmpeg executables,
  where the existing frozen-child `DYLD_LIBRARY_PATH` points. Collector tests
  verify the isolated placement and fail if the required FFmpeg dylib set is
  absent. The focused collector/environment/GIF suite passed (44 tests);
  subsequent hosted native macOS verification is recorded below.
- [ ] Follow-up to `f1d6930`: the macOS collector now examines both resolved
  executable prefixes, rejects conflicting same-name FFmpeg libraries, stages
  loader-visible aliases as real files, and retains original sources for
  licensing notices. The strict FFmpeg/ffprobe self-checks are unchanged.
  Pushed-commit runs
  [52074541550](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52074541550)
  and
  [52074541565](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52074541565)
  were initially `action_required` with zero jobs. The earlier pre-window
  hang remains undiagnosed; see the subsequent hosted rerun below.
- [ ] Local Ubuntu follow-up on `9eabdc4`: the existing onefile build and its
  offline capability/self-test audit passed, followed by five packaged launches
  under the hosted 75-second timeout and elapsed/spread limits. All five exited
  0 in 6.78–6.98 seconds; each logged module, settings, main-window creation
  and show markers. The intermittent hang did not reproduce, so its root cause
  remains unknown; see the subsequent hosted Ubuntu onefile pass below.
  The combined FFmpeg collector/environment and Atlas shading, material,
  complexion, Details, workflow/history, core and brush regressions passed
  locally (318 tests); CodeQL reported no Actions or Python alerts.
- [x] On `9eabdc4`, attempt 2 of
  [fresh-machine run 52077179821](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52077179821)
  passed all six Windows, Ubuntu and macOS folder/onefile jobs, including
  offline runtime/conversion checks and packaged-app verification. Attempt 2 of
  [Windows build run 52077179812](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52077179812)
  passed both package configurations and all three native DPI jobs. This
  confirms the tested macOS configurations and one Ubuntu onefile run; it
  does not explain or rule out the earlier intermittent Ubuntu startup hang.
  Later runs on `02f97e2` require approval and are not validation results.
- [x] On `efcd74e`, attempt 2 of
  [fresh-machine run 52080731790](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52080731790)
  passed all six Windows, Ubuntu and macOS folder/onefile jobs.
  [Windows build run 52080731780](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52080731780),
  attempt 2, passed both executable builds and all three native DPI jobs.
  These passes do not explain the earlier intermittent Ubuntu onefile hang.
- [ ] Run `52053708941` one-file diagnosis: the Windows folder audit and Ubuntu
  one-file audit passed. The Windows one-file executable was built, then its
  first packaged launch showed the window, requested the 1.5-second smoke
  exit, and logged exit code 0, but the parent verifier reached its 25-second
  wait timeout. This supports a cold one-file startup/shutdown budget issue,
  not an application validation failure; it does not establish a thread or
  cleanup leak. The Windows one-file wait is now bounded at 35 seconds, while
  the stricter 20-second smoke-elapsed checks remain unchanged. A hosted
  Windows one-file pass is still required to confirm the adjustment.
- [x] Continue shared visual-browser integration: Alpha Painter, Converter,
  GIF Builder, Video Builder, and Atlas batch replacement now use
  tool-specific remembered locations and route multi-selection through their
  existing loaders/replacement path. Existing shared browser location settings
  migrate as the initial fallback. The browser retains its native picker and
  tooltip registration; image alpha previews are composited over the active
  theme palette, and video metadata probing runs asynchronously with a bounded
  probe timeout.
  Focused browser/GIF/Video/Atlas/Alpha/Converter/tooltip layout regressions
  passed (205 passed, 4 deselected); Windows build-script contract checks
  passed (2). The full Converter layout selection also exposed the separate
  compact queue-visibility assertion in
  `test_queue_shows_multiple_files_and_precedes_output`, where the list starts
  immediately below the viewport. Follow-up: responsive reflow now moves the
  queue above the workspace splitter at compact widths while retaining its
  input-panel placement at wide widths. The strict test still requires at least
  two visible rows and queue placement before Output; it passed in the focused
  layout run below.

## Stages

### 1. Stability, layout, performance, and regression baseline

- [x] Bound Atlas material tiling: render only the selected region, avoid the
  expanded tile canvas and per-tile Python loops, and reject scaled tiles above
  the configured pixel working limit before allocating them. Atlas core/UI
  suites passed (22 tests) including offset/alpha semantics and oversized-scale
  rejection. This is one targeted guard, not completion of the application-wide
  memory/performance audit.
- [x] Re-run Alpha, Converter, and Video compact-layout suites (114 passed),
  and media-recovery, worker-cancellation, and malformed-image suites
  (48 passed, 7 subtests). These runs preceded subsequent UI edits and are a
  partial baseline only; other layouts, lifecycle/project coverage, and
  large-media acceptance remain open.
- [x] Re-run atomic-output and SVGZ-input regressions (70 passed). This does
  not establish broader export or malformed-media coverage.
- [x] Re-run TIM and XNB handler regressions (45 passed). This does not
  establish coverage of all supported formats or large-media behavior.
- [x] Refresh Video adjustment/trim label minimum heights when fonts or styles
  change to prevent the white-point label from clipping at larger font sizes.
  The ordered suite leading into GIF/Video builder font acceptance passed
  (339 tests); whole-suite acceptance remains open.
- [x] Stream Video Builder GIF exports instead of retaining the rendered
  sequence, coalesce identical frames with GIF delay-limit splitting, and
  retain cancellation/staged-output cleanup. Combined video responsiveness
  and precise-frame suites initially reported five shutdown failures caused by
  duplicate dialog and main-window settings syncs. Idempotent dialog cleanup
  and coordinated parent shutdown fixed those cases; responsiveness,
  precise-frame, and workspace suites then passed (218 passed, 1 skipped).
  That run preceded the final settings edits. Nine selected GIF cases also
  passed with Pillow 10.0.0.
- [x] Re-run targeted Converter/Video layout, project/recovery, cancellation,
  large-media, and Qt lifecycle checks. Converter behavior/journal/layout and
  malformed-image regressions passed (335 passed, 3 skipped, 2,653 subtests);
  combined Video tests passed (498 passed, 12 skipped, 7 subtests), including
  a 3,000-frame random-seek clip. The Linux 15-cycle MainWindow resource
  plateau, GIF shutdown, and GIF frame-picker style-change checks passed
  (8 tests). These focused passes do not resolve the historical whole-suite
  abort/hang or establish native Windows execution.
- 2026-12-26 workflow triage: Windows Converter recovery and packaged
  FFmpeg/ffprobe checks passed in
  [run 52015716138](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52015716138);
  offline Windows package/video checks also passed. Remaining failures were
  the four Windows Atlas inspector/Smart Apply DPI cases, compact Converter
  focus reveal in both package modes, the unsupported-bitcount DDS manifest
  case, and macOS FFmpeg/ffprobe dyld symbol resolution in both package modes.
  The Atlas mesh controls now use a bounded, vertically scrollable editor and
  long material/region form rows wrap; the Converter reveal keeps a four-pixel
  viewport margin. The unchanged DDS manifest now passes because the loader
  reports both the fallback error and Pillow's specific unsupported-bitcount
  detail. Frozen macOS children now use the PyInstaller bundle root for their
  private dylib search path instead of inheriting host/Qt loader paths; this
  macOS change still requires package-runner confirmation.
  Focused Atlas/Converter UI tests passed (175); the combined Atlas,
  Converter-layout, DDS, and subprocess-environment tests passed (104). The
  exact downloaded DDS sample also passed its unchanged manifest expectation.
  Linux reproductions passed where the Windows failures do not reproduce.
  Runs
  [52021887550](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52021887550)
  and
  [52021887530](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52021887530)
  cover commit `9550aa9` but are `action_required` with zero jobs; await owner
  approval before treating Windows/macOS package checks as verified.
- 2026-12-26 follow-up on
  [Windows build 52022072729](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52022072729)
  and
  [fresh-machine validation 52022072753](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52022072753):
  four packaged runtime jobs passed (Windows folder/onefile and Ubuntu
  folder/onefile; job IDs `160849986143`, `160849986402`, `160849986260`,
  `160849986238`). The two macOS variants still fail: FFmpeg reports missing
  `_av_bsf_graph_alloc`, and ffprobe reports missing
  `_av_gain_map_params_alloc`. Both reports locate the executables under
  `imageio_ffmpeg/binaries`; the previous broad `_MEIPASS` DYLD search could
  select conflicting libraries elsewhere in the frozen app. The subprocess
  environment now searches the directory containing the bundled executables.
  This code path still needs macOS packaged-runner verification.
  Windows native Qt jobs at scale factors 1, 1.5, and 2 all failed the same
  strict mesh viewport assertions at 640×480 and 1280×720: the mesh viewport
  was 113 px wide while the spin-box row was 177 px, placing a control at
  x=-64. Mesh points now stack the X/Y editors and use width-neutral list
  items; the regression continues to require the last control to fit and now
  also requires no horizontal scrolling.
  Both Windows package modes reached packaged GUI acceptance and failed in
  scale-1 light/compact Converter on the Advanced disclosure's focus-visibility
  assertion. The failure report was uploaded; no screenshot for that case was
  produced because capture follows the assertion. The existing focus-scroll
  algorithm remains in place with a larger viewport margin.
  Focused local verification: the strict Atlas mesh test passed at scales 1,
  1.5, and 2 (6 passed); Atlas UI, Converter layout, subprocess environment,
  bundle dependency, and GUI report suites passed together (130 passed);
  release-readiness checks passed (50 tests, 44 subtests). Linux cannot
  reproduce the Windows-only geometry or validate macOS dyld resolution.
  Targeted fixes are on commit `46ae905`; packaged Windows/macOS results remain
  pending a fresh run. The latest
  [Windows build 52025467670](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52025467670)
  and
  [fresh-machine validation 52025467664](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52025467664)
  are `action_required` with zero jobs on commit `d2e338c`; repository-owner
  approval and execution are required to verify the fixes.
- 2026-12-27 follow-up: attempt 2 of
  [Windows build 52025467670](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52025467670)
  passed all three native Qt DPI jobs, including the Atlas mesh assertions.
  Attempt 2 of
  [fresh-machine validation 52025467664](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52025467664)
  passed Windows and Ubuntu folder/onefile runtime jobs. These seven passes
  apply to commit `d2e338c`; do not treat the other four jobs as passed.
  Both Windows package modes still fail at scale 1 in the light/compact
  Converter case: `focus_visible` finds the Advanced toggle's bottom-right
  corner outside the outer viewport after focus. The earlier margin increase
  did not fix that failure. Both uploaded reports stop at the same assertion;
  neither contains a screenshot of that failing state. The acceptance report
  now records the viewport coordinates and scrollbar positions in that
  assertion and saves a screenshot on failure, without relaxing the check.
  Both macOS package modes still fail FFmpeg and ffprobe self-checks with
  missing `_av_bsf_graph_alloc` and `_av_gain_map_params_alloc`, respectively;
  the narrowed DYLD search was not sufficient. Their uploaded artifacts contain
  only audit logs, not the packaged executables or libraries. Consequently the
  actual Mach-O load commands, library versions, symbol providers, and dyld
  resolution in those failed bundles cannot be determined from those artifacts.
  Failed macOS builds now upload their package for direct inspection. A new
  approved run is needed before diagnosing the exact library conflict or making
  a non-speculative macOS fix; neither remaining issue is marked resolved.
- 2026-12-27 review of attempt 2 in
  [Windows build 52031932551](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52031932551)
  and
  [fresh-machine validation 52031932563](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52031932563):
  the three native Windows Qt/DPI jobs passed. Both Windows packaged modes
  passed their runtime capability audit and all 28 packaged self-tests, then
  failed only in GUI acceptance for the light-theme, compact Converter case.
  The strict focus check reports the Advanced disclosure at `(14, 476)`–
  `(845, 519)` in an outer viewport of `866×497`, with the outer scrollbar at
  `761` and inner scrollbar at `0`; the requested 900×700 window was 900×689
  on the runner. The failure screenshot is present in the Windows folder
  validation artifact. Compact workspace organization now places the
  Advanced disclosure group before output controls; the viewport assertion
  and existing reveal margin remain unchanged. Re-run both package modes to
  confirm this focused layout change on Windows.
  Fresh-machine Ubuntu and Windows folder/onefile packaged jobs also passed,
  for seven passing hosted jobs total across these two runs. Both macOS modes
  still fail the packaged FFmpeg/ffprobe self-checks: FFmpeg cannot resolve
  `_av_bsf_graph_alloc`, ffprobe cannot resolve `_av_gain_map_params_alloc`,
  and the audit marks `video_runtime_ready=false` (`missing ffmpeg runtime`).
  Keep this as a separate macOS packaging task; do not make further
  speculative loader-path changes without direct library-resolution evidence.
- 2026-12-27 verified baseline on `8a51258`:
  [Windows build 52061900777](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52061900777)
  completed successfully. All five jobs passed: PyInstaller Windows folder
  and onefile builds/runtime audits, plus native Windows Qt acceptance at
  scale factors 1, 1.5, and 2. In
  [fresh-machine validation 52061900778](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52061900778),
  all four Windows/Ubuntu packaged runtime jobs passed (folder and onefile on
  each platform; job IDs `160977765696`, `160977765935`, `160977766000`,
  `160977766061`). The workflow overall failed only because the two macOS
  packaged runtime jobs still fail their FFmpeg/ffprobe capability checks;
  those jobs and the unresolved macOS symbol resolution remain separate
  release requirements. This establishes the Windows/Ubuntu packaged runtime
  baseline at `8a51258`; it does not establish packaged GUI acceptance or
  macOS compatibility.
- [ ] Review image, GIF, texture, and video decode/preview/history/undo paths
  for bounded memory. Implement adaptive limits, lazy decoding, bounded caches,
  or disk-backed intermediates where measurements show they are needed.
- [ ] Keep expensive work off the UI thread where appropriate; verify progress,
  cancellation, partial-failure handling, and cleanup of workers, images,
  temporary files, timers, and Qt resources. Atlas region detection for images
  at or above 1,048,576 pixels now runs on a worker using an immutable snapshot;
  cancellation, stale-result invalidation after settings/image changes, close
  draining, and preservation of the existing candidate-review state are
  covered. This is a partial responsiveness improvement, not adaptive memory
  control: detection still has synchronous paths and cooperative cancellation
  cannot interrupt every NumPy operation. Full 4096²/8192² responsiveness,
  bounded peak memory, and broader worker/lifecycle acceptance remain open.
- [ ] Establish repeatable full-suite execution and record failures rather than
  excluding tests or treating a timeout as a pass.
- **Acceptance:** affected focused suites pass; resource and responsiveness
  tests demonstrate bounded behavior; no unresolved known crash or layout
  failure is labeled complete.

### 2. Complete Texture Atlas Builder

- [x] Move atlas editing out of Alpha & RGBA Adjuster. It now offers **Show
  Atlas** and **Open in Texture Atlas Builder**; the latter transfers the
  displayed regions without rescanning and confirms before replacing an open
  Builder workspace. The legacy `alpha_preview_detect_atlas` preference is
  retained. Alpha/Atlas handoff, saved-preference, stale-source, error and
  layout regressions passed (91 tests); existing core detector coverage
  remains.
- [x] Add bounded 4-connected alpha-island fallback when grid detection finds
  no regions, preserving existing grid results and limiting pixel count and
  fragmentation. Island regions now carry sorted row-span masks, preserving
  concavities and transparent holes through extraction, material application,
  replacement, reconstruction, project persistence, and Builder resizing.
  Alpha's Show Atlas reuses this detector and transfers masks without
  rescanning. The focused Atlas suite passed (80 tests); 300 earlier randomized
  comparisons passed. General opaque signal-based segmentation, large/highly
  fragmented fallback inputs, and synchronous grid detection remain open.
- [x] Add a core-only linked-edge blending primitive with forward/reversed
  alignment, irregular-mask protection, alpha preservation, and unchanged
  non-target pixels. The Atlas core suite passed (9 tests) and the existing
  Atlas UI suite passed (9 tests); this does not yet expose manual links in
  the UI or provide persistent/multi-edge seam relationships.
- [x] Expose single-pair manual linking in the Seams panel with region/edge
  selectors, alignment reversal, locked-region safeguards, undo/recovery
  integration, and self-connected opposite-edge handling. Atlas core/UI tests
  passed together (20 tests). Queued same-atlas links are now also persisted
  in projects, templates, and recovery, with invalid/stale records discarded
  safely; cross-file seam graphs and confidence suggestions remain open.
- [x] Add a core-only, versioned workspace manifest for grouping legacy
  atlas projects with stable workspace, file, and region identifiers. Read-only
  migration preserves existing project files; resolution validates project
  identity and region definitions and rejects stale index bindings or paths
  outside the workspace. Explicit reconciliation can relink and preserve IDs
  for caller-mapped regions after edits or reordering without guessing. The
  implementing agent reported 58 passing workspace and Atlas core tests.
  This is not integrated into Builder and does not yet support material/seam
  projects, shared transactions, or IDs for materials, masks, meshes,
  controls, seam links, and corner groups.
- [x] Blend horizontal and vertical self-wrap edges from one original pixel
  snapshot, combine overlapping corner bands symmetrically, and process large
  corners in bounded chunks. Preserve alpha/protected pixels and leave
  unrelated pixels unchanged. The full focused Atlas core/detection/material/
  contour/preset run passed (114 tests), including chunk-size and corner
  regressions. Simultaneous multi-edge correction across separate regions or
  files remains open.
- [x] Queue multiple region-edge pairs and correct them simultaneously from
  one source snapshot, averaging shared-corner contributions. Blend distance
  and strength are adjustable; locked/protected pixels and alpha are preserved,
  and the correction is undoable. The expanded Atlas core/UI run passed
  (116 tests). Same-atlas link definitions now round-trip through projects,
  templates, and recovery, and queue edits schedule recovery. Cross-file seam
  graphs remain open.
- [x] Add alternating horizontal/vertical mirror choices to the Atlas tiled
  preview and refresh the view when counts or mirror modes change. Core and UI
  suites passed together (26 tests), including exact pixel/alpha arrangement,
  unchanged source pixels, boolean validation, and live dimension updates.
  Persist row/column counts and mirror choices with project/recovery settings;
  older or invalid settings restore safe defaults. The expanded Atlas core/UI
  suites passed together (27 tests), including project round-trip, safe
  defaults, boolean/type checks, and spin-box range clamping. Radial/custom
  wrap modes remain open.
- [ ] Finish automatic/manual island detection, rectangular/irregular
  selection, extraction, replacement, and exact reconstruction while preserving
  placement, proportions, transparency, shading, and detail. Detected masks
  now expose draggable, multi-ring contours, including concavities and holes;
  source pixels and soft alpha remain unchanged when editing the selection.
  Contours persist in projects and undo/redo, and legacy masks remain intact
  until edited. The contour and Atlas regression suite passed (107 tests).
  Grid detection remains synchronous and general segmentation is incomplete.
- [x] Add connected color selection on the current atlas with adjustable
  seed-relative RGB and alpha tolerances and a non-destructive preview.
  Selected bounds and masks use the existing region history. Selection is
  four-connected by default, with optional eight-connected diagonal growth,
  capped at 16,000,000 pixels and 8,192 runs, and cannot infer soft edges
  outside the chosen tolerances. Detector and dialog tests passed
  (29 tests). An optional neighbor-gradient limit now permits gradual texture
  variation while stopping at local color edges; the seed-relative color and
  alpha bounds still apply. Detector and dialog regressions passed (37 tests).
  Full-resolution candidate ranking now exposes cooperative cancellation and
  a delayed progress/cancel dialog; RGB comparisons avoid needless full-image
  widening and luminance conversion uses bounded chunks. Dialog close waits
  for selection cancellation to unwind before releasing its source image;
  parameter changes cancel and restart the latest request.
  Linux offscreen
  tests passed for the 8,388,608-pixel HD case, exact mask/run output,
  cancellation, dialog cancellation/close/restart, and Atlas core (121 tests
  across the focused seed/dialog/core command); Atlas workflow end-to-end
  tests separately passed (53). A measured uniform 4096×2048 selection took
  1.14 seconds at 165,208 KiB peak RSS; candidate ranking on the same
  synthetic image took 3.07 seconds at 227,760 KiB peak RSS. These are local
  Linux synthetic measurements, not Windows, textured worst-case, full
  16-megapixel, or populated visual acceptance. Four-connected growth can
  split sharp texture or merge similar neighbors; it is not general pattern
  segmentation. Commit `336e316` passed 121 focused seed/dialog/core tests
  and 53 Atlas workflow end-to-end tests; CodeQL reported zero Python/Actions
  alerts and secret scanning found no secrets. Its Windows build
  [52160890705](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52160890705)
  and fresh-machine validation
  [52160890652](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52160890652)
  currently require action and have zero jobs; these are not validation
  results, and no routine approval/retry was requested.
- [x] Add offline, user-supplied material application to selected rectangular
  and polygon-masked regions using planar, radial, and four-corner perspective
  mapping. The Builder provides a non-destructive preview, draggable
  perspective corners, and an explicit Apply action. The image-ownership
  regression now passes in the 60-test Atlas core/UI run. This is a generic 2D workflow, not
  a tested library of per-category presets or geometry-aware 3D projection.
- [x] Add adjustable scale, rotation/direction, offset, repetition, horizontal
  and vertical mirroring, blend opacity, source-shading preservation, and
  deterministic repeat variation. Source alpha and atlas placement are
  preserved by default. Core and UI suites passed (10 and 19 tests,
  respectively). Reusable material presets now save validated mapping controls
  independently of a source image, atlas regions, and material-file contents.
  A reload-selection regression was fixed so persisted presets are selected
  when a Builder opens. Focused Atlas core/mapping/UI/preset suites passed
  (87 tests), including the independent preset suite (9 tests).
- [x] Add independent horizontal and vertical repeat-frequency factors to the
  main Builder material workflow. Both default to 1, preserving existing
  output; values are bounded to 1–32 and persist with project/recovery settings
  and reusable presets. Core output/validation, UI argument/persistence, and
  preset round-trip tests pass. The focused Atlas core/UI/material/contour/
  preset/seam/workflow, standalone cross-file material, and three-mode tooltip
  suites passed together (284 tests). Both the primary Builder and standalone
  cross-file preview expose these factors.
- [x] Add bounded offline orientation assistance: estimate the selected mask's
  dominant image-space axis from its shape and let the user apply the suggested
  angle as an editable material direction. Rectangular, polygon, contour-with-
  hole, mask-run, ambiguous-shape, malformed-input and work-bound cases are
  covered. The combined focused Atlas/cross-file/tooltip suite passed (284
  tests). This only suggests a 2D principal-axis direction; it does not
  automatically map curved, branching, radial or architectural shapes, infer
  3D UV topology, or replace manual mapping controls.
- [x] Add independent horizontal/vertical quadratic bends for planar material
  mapping, with live controls, zero defaults, project persistence, and
  atlas-coordinate continuity for all-region application. The Atlas
  mapping/core/UI suites passed (94 tests: 27 mapping, 12 mapping UI, 33 core,
  22 UI). This bends sampling coordinates only; arbitrary mesh deformation
  remains distinct from the fixed-boundary mesh mapping below, and editable
  vector curvature is still unimplemented.
- [x] Add optional fixed-boundary 4×4 material-coordinate mapping with four
  draggable interior vertices, normalized editable controls, non-destructive
  preview, validated rejection of folded/nearly singular triangles, and
  undoable application. Mesh controls persist in projects/recovery and
  reusable material presets. Focused Atlas suites passed (135 tests). The
  region boundary and silhouette do not deform.
- [x] Extend fixed-boundary material mapping to adjustable rectangular grids
  with draggable interior points, preview, project/preset persistence, legacy
  four-point compatibility, and bounded mesh processing. The focused Atlas
  regression suite passed (136 tests), followed by 90 focused tests after
  additional malformed/oversized preset cases. The UI supports 2–16 rows and
  columns, resets points on resizing, and applies mesh to one region. This is
  not arbitrary silhouette deformation: the grid boundary remains fixed, and
  the complete 2D stage remains open.
- [x] Add an independent inverse-sampling mesh mapping mode. It keeps atlas
  pixels, region masks, alpha, placement, and unrelated pixels as the final
  coverage constraints while barycentrically mapping material coordinates
  through a validated regular grid. Selectable/draggable handles, pins,
  reset, adjustable 2–16 grid density, live preview, apply/undo, and
  project/recovery/preset persistence are covered. Validation rejects
  out-of-range, folded, inverted, degenerate, oversized, and malformed meshes.
  The complete focused Atlas core/UI/material/contour/preset/workflow suite
  passed (192 tests). Contour-constrained mapping has since extended this mode.
- [x] Add dependency-free constrained triangulation for simple contour rings:
  robust orientation checks, even–odd nesting, deterministic hole bridging and
  ear clipping, disconnected components/nested islands, validated budgets, and
  a documented pixel-cell raster-mask alternative. The triangulation agent's
  dedicated suite passed (22 tests), covering concavities, holes, nesting,
  order/winding, exact area/parity, invalid geometry, and bounds.
- [x] Integrate the triangulation with the Builder's silhouette mesh mapping.
  It inserts eligible boundary and interior sampling-grid vertices, maps
  material UVs piecewise through the constrained mesh, and shows the active
  refined triangles in the non-destructive preview. Raster masks with
  self-touching contour boundaries can use bounded pixel-cell triangulation.
  Alpha, holes, placement, unrelated pixels, source geometry, and existing
  planar/radial/perspective/regular-mesh modes remain protected. Save/reopen,
  pin, preview, apply, undo, and malformed-shape regressions passed in the
  broader Atlas suite (273 tests); the contour/material/UI subset passed
  separately (95 tests). Raster fallback is staircase-shaped and limited to
  8,192 triangles; excessive/unsupported geometry reports an error in this
  mode while existing mapping modes remain usable.
- [x] Add selectable/draggable contour-vertex material sampling handles,
  including hole vertices, pin/reset, non-destructive preview, project
  restoration, and association across atlas undo/redo. The implementing agent
  reported 195 focused mapping/contour/Builder tests passed, including grid
  edit/resize rejection across modes and invalid project restoration. This
  supports up to 256 contour vertices and rejects inverted sampling triangles.
  Handle changes are not individual undo steps or material presets; raster
  cell-edge clipping can leave degenerate sampling triangles, and at capacity
  the oldest stale contour-history record may be discarded.
- [x] Expose arbitrary interior material handles in Atlas Builder. Canvas clicks
  add handles; selection, dragging, pinning, deletion, reset, localized influence,
  live preview, visible constrained-mesh connections, validation rollback, project
  and recovery persistence, preset reuse, Details-layer conformation, and
  transactional undo/redo are integrated with the existing contour mesh. Invalid,
  folded, out-of-region, duplicate, and over-budget mappings retain the last valid
  state. Original region geometry, alpha, placement, and protected pixels remain
  unchanged. Focused material, Builder UI, preset, Details, contour, and tooltip
  regressions passed (234 tests); interactive canvas-add, influence, preset/project
  round-trip, and undo/redo coverage is included.
- [x] Combine overlapping free-handle influence with deterministic, bounded
  displacement weighting. Handle insertion and falloff accumulation now use stable
  coordinate ordering, and overlapping weights are normalized instead of
  amplifying UV displacement without limit. The focused mapping, UI, constrained
  triangulation, and contour regression suites passed (166 tests), including
  reversed input order, nearby deformation, and fixed boundary samples.
- [ ] Continue arbitrary interior deformation with curved directional material
  flow and editable automatic suggestions for branching, radial, and architectural
  regions. Dominant-axis orientation remains a 2D starting suggestion, not
  curved-flow or UV-topology reconstruction.
- [x] Add an editable flow-handle suggestion action for the selected silhouette.
  Bounded mask sampling places free handles near transverse medians across the
  region's dominant axis; ambiguous shapes return no suggestions. The Builder
  applies the existing orientation suggestion where available, validates each
  handle against the constrained mesh, and records the result through existing
  preview, project/recovery, and undo/redo paths. Focused material, mapping UI,
  triangulation, contour, and tooltip regressions passed (189 tests). These are
  starting points for manual refinement, not an automatically computed curved
  UV field; branching, radial, and architectural flow remain open.
- [x] Add an opt-in **Auto-fit curved flow** action for selected silhouette mesh
  regions. It estimates a sampled centerline, bends editable material UV
  handles toward its end-to-end chord, and retries weaker/local deformation
  only when the existing mesh validator rejects a candidate. The preview
  leaves source pixels unchanged, is undoable, and saves through the existing
  project/recovery and preset handle representation. Selected-region material
  rendering now also excludes overlapping locked-region masks. This bounded
  2D heuristic is not semantic shape recognition, full Smart Apply, or a
  general solution for branching/radial shapes; users must review and refine
  the preview. Unclear or invalid candidates retain the prior mapping. The
  focused Atlas core, UI, mapping, contour, preset, Details, protection and
  tooltip suites passed (332 tests).
- [x] Apply one planar material in atlas coordinates across unlocked rectangular
  and polygon regions in the current atlas, with non-destructive preview,
  alpha, shading, masks, locked-overlap protection and one undo checkpoint.
  Repeating and atlas-fitted modes, rotated phase and project scope persistence
  are covered by the 60-test Atlas core/UI run. Each unlocked region is limited
  to 4 million pixels and the sum of all region bounding-box areas to 16 million.
- [x] Bound repeated preparation in all-region rendering: fit the
  non-repeating atlas-sized material and build its sampling array once per
  preview or application, reusing them across regions and releasing them on
  success or failure. Focused material core tests passed (16); the Atlas
  core/UI rerun passed (63), including preview, apply and undo.
- [x] Re-run the expanded Atlas detector, UI, material, seam-evidence, and
  Alpha handoff regressions after the latest Atlas/UI edits: 76 tests passed.
  This remains focused coverage; the acceptance gaps below are still open.
- [x] Expose precise gutter tolerance and an opaque-gutter toggle alongside
  the existing minimum-size and alpha-threshold controls. Detection settings
  round-trip through projects, templates and recovery, restore safe defaults
  for legacy/invalid data, and retain regions on failed scans. Builder UI
  regressions passed (33 tests).
- [x] Detect bounded opaque islands against a uniform image border when grid
  detection is inconclusive, preserving pixel masks and prioritizing existing
  grid/alpha paths. Flat irregular objects are supported, and an adjustable
  per-channel border-color tolerance handles bounded border noise; zero
  tolerance preserves exact-match behavior. Detection settings persist through
  projects, templates, and recovery. Core tests passed (39); focused Builder
  detection/persistence tests passed (9, 16 deselected). Border-touching
  objects, internal background-colored details, varied/noisy backgrounds,
  large images, and highly fragmented inputs remain ambiguous or unsupported.
- [x] Extend the uniform-opaque-border fallback to textured regions with
  partially transparent edges while respecting the alpha threshold and
  preserving transparent holes. Transparent-border images retain the alpha
  island fallback, including flat islands. Atlas core/UI/material regressions
  passed (91 tests). General opaque segmentation remains open.
- [x] Add an opt-in bounded border-seeded opaque-background fallback for gentle
  gradients and texture. The detector requires a fully opaque border within a
  configured cumulative color range, then floods only through neighboring color
  steps within the configured edge sensitivity; grid and established flat-border
  detection keep priority. Irregular foreground masks, manual contour correction,
  alpha and atlas placement remain supported, and ambiguous borders fall back
  without inventing regions. The sensitivity controls live in a collapsible
  advanced detection group and round-trip through projects/templates/recovery.
  Focused core, Builder, and three-mode tooltip regressions passed; the expanded
  Atlas detection, seam, workspace, protection, and tooltip run passed (113
  tests). This conservative border-connected fallback does not segment touching
  foreground objects by their internal material boundaries; general pattern and
  touching-region segmentation remain open.
- [ ] Support material continuity and seamless connections across multiple
  regions, separate texture files, and self-wrapping textures. Builder now
  opens separate two-image planar material and linked-edge preview dialogs,
  which export new PNG copies without overwriting existing files. The material
  dialog uses shared coordinates with live preview, shading, bend, mirroring,
  variation, and source-sized grayscale silhouette/protection masks. The edge
  dialog queues multiple cross-file or self-links and corrects them together,
  including overlapping corners; each link supports alignment, reversal,
  offset, and wrapping. A global RGB-distance filter skips dissimilar pairs.
  Both dialogs support grayscale shape and protection masks. These
  dialogs do not change the current workspace,
  participate in its undo/project history, or provide a cross-file graph.
  Mapping/dialog regressions passed (18 tests), and linked-edge/dialog
  regressions passed (19 tests). Later silhouette/material regressions passed
  (22 tests), linked-edge core regressions passed (14 tests), and the queued
  dialog regressions passed (15 tests). Mask-scan work is bounded for both
  edge lengths. Both dialogs now save and restore their own versioned JSON
  projects with external image/mask references and no-overwrite saves;
  material projects preserve transforms and regions, while seam projects
  preserve the queue and per-link alignment. Their project regressions passed
  (53 material tests and 28 seam-dialog tests). Reloading either source clears
  the seam queue; these separate two-image projects do not integrate with the
  Builder workspace or undo history and do not provide a general multi-file
  graph or per-link masks. In the primary Builder, radial mapping now also
  uses one atlas-coordinate center/radius across all unlocked regions, with
  shared repetition, rotation, ellipse and seam settings; preview/apply is
  transactional and honors protected masks and alpha. The expanded focused
  Atlas core/material/UI/continuity/preset/tooltip suite passed (230 tests).
  Queued same-atlas Builder seam links now also participate in its image,
  region, and detail undo/redo snapshots, including queue, remove, clear, and
  correction operations. The expanded Atlas detection/seam/workspace/protection/
  tooltip regressions passed (113 tests). The standalone two-image dialogs still
  do not join Builder history. Full cross-file workflows and the integrated
  workspace remain incomplete.
- [x] Add independent horizontal/vertical repeat-frequency factors to the
  standalone cross-file material API and preview dialog; factors are bounded
  to 1–32 and saved in its JSON project. Existing v1 projects without these
  new optional controls load with frequency 1, preserving prior output.
  Cross-file mapping/dialog and the complete focused Atlas/tooltip suites
  passed together (277 tests). This does not integrate the standalone dialog
  into the Builder workspace or create shared cross-file undo/history.
- [x] Add an optional connected-endpoint correction to the standalone
  cross-file seam dialog. At full strength, eligible unprotected edge
  endpoints in a linked group share one original-color average; the setting
  supports preview, export, and project reload, while older projects default
  to the existing correction behavior. Color filtering, shape masks, alpha,
  protection and partial strength remain in effect. The focused linked-edge
  core/dialog suite passed (47 tests). Protected endpoints and partial
  strength can intentionally prevent equality. This does not yet create a
  workspace-wide corner graph or shared undo across files.
- [ ] Integrate edge, contour, color, pattern, and transparency detection for
  opaque atlases, partially transparent boundaries, and transparent holes.
  Alpha-island masks now preserve holes and concave boundaries when grid
  detection falls back to alpha; opaque segmentation supports reliable
  uniform/tolerance-bounded borders, including objects occupying most of the
  atlas, but does not provide general color/pattern matching or all partially
  transparent boundaries. A majority-foreground opaque-object regression
  passed in the focused detector run (15 tests); explicit per-region alpha
  overrides are still absent.
- [x] Add an explicit seed-based split for an existing editable region. The
  connected selection is clipped to the parent's rectangle/polygon/contour/run
  mask, and the operation replaces the parent with the disjoint remainder plus
  a new child mask without changing source pixels or alpha. Locked regions and
  seeds outside the active shape are rejected; undo/redo and project persistence
  reuse existing region history. This is a manual 4-connected color split, not
  automatic touching-pattern segmentation or a guarantee that similar-colored
  objects can be separated.
- [ ] Add explicit placement/orientation/dimension overrides and material
  continuity across regions and files. Current operations preserve the source
  extent and alpha by default and offer opacity/shading/variation controls, but
  do not expose all requested per-region overrides or cross-file continuity.
- [ ] Keep all core atlas workflows offline and independent of external
  applications, network services, and optional 3D dependencies.
- [ ] Add seam suggestions with calibrated confidence, manual edge linking,
  and corrections across regions, separate files, and self-connected textures.
  Do not claim guaranteed detection from flat textures alone.
- [x] Protect every locked region by its actual rectangle, polygon, run mask,
  or contour in wrapping, single-pair, and queued seam corrections. The
  focused Atlas and workflow regression run passed (249 tests); the broader
  seam-matching requirements remain open.
- [x] Exercise representative 2D Builder workflows for curved creature
  material, irregular building wood, soft-alpha foliage, and queued protected
  seams with project, undo/redo, and reconstruction checks (4 tests). These do
  not establish arbitrary mesh or the complete cross-file workflow.
- [ ] Support color, brightness, contrast, pattern, direction, and transparency
  matching; simultaneous multi-edge/corner correction must preserve unaffected
  pixels and intentional boundaries.
- [ ] Add horizontal, vertical, mirrored, radial, both-axis, and custom
  wrapping with live previews; templates, material libraries, seam
  relationships, batch work, project persistence/recovery, and undo/redo.
  Radial material mapping now supports adjustable center, radius, ellipticity,
  angular/radial repetition, rotation, and circular seam blending through the
  existing mask, shading, and deformation paths. The controls persist in
  Builder projects/recovery and reusable presets; seam blending reuses the
  existing wrapping correction. The all-unlocked Builder scope additionally
  shares radial sampling coordinates across multiple atlas regions and supports
  preview/apply/undo while preserving gaps, masks and alpha. The focused Atlas
  core/material/UI/continuity/preset/tooltip suites passed (230 tests). Cross-file
  material continuity, linked seam graphs, reusable libraries, and the
  integrated multi-file workspace remain incomplete.
- [ ] Evaluate optional 3D import, UV detection, geometry-aware projection, and
  seam correction without making core use depend on 3D packages, external
  applications, or online services. The current Atlas workflow is 2D only and
  has no model/UV import dependency. Isolated optional format adapters and a
  UV-triangle overlay are a possible direction; implementation, format
  coverage, and 2D-only compatibility tests remain outstanding.
- [ ] Define an extensible offline extraction-adapter interface and add
  verified adapters for explicitly supported formats. Document exact format
  and version coverage; never claim universal game extraction support.
- [ ] Add a dedicated Details workspace within Atlas Builder for imported
  character, clothing, creature, and arbitrary surface details without a
  predefined UV layout. Support independent non-destructive layer visibility,
  opacity, masks, blending, placement, transforms, and deformation.
- [x] Add an initial Details tab with up to 16 embedded image layers, numeric
  placement/scale/rotation, opacity, visibility, ordering, removal, history,
  project/recovery persistence, canvas and tiled preview, and reconstructed
  PNG output. Layers retain the underlying atlas alpha and respect locked and
  unlocked region shapes. The implementing agent reported 149 Atlas tests and
  three Details workflow tests passing. Masks, blend modes, basic mean-RGB
  matching, feathering and before/after preview were implemented in subsequent
  items below. Direct canvas manipulation/deformation, material-aware matching,
  editing tools and the remaining acceptance below are still outstanding;
  extraction and base-editing operations use base pixels.
- [x] Add persisted independent grayscale masks and Normal, Multiply, Screen,
  and Add layer blending. Mask import, clearing, project/recovery, undo/redo,
  alpha preservation and locked-region clipping are covered by the Details
  workflow tests; legacy layers without these settings default to an empty
  (fully enabled) mask and Normal blending. Focused Details, workspace and
  Atlas core suites passed (63 tests).
- [x] Add undoable Mirror Copy for a selected layer, including its independent
  mask, transform, opacity, visibility and blend mode. The copy is positioned
  across the atlas and remains subject to layer-count, embedded-byte,
  transformed-pixel, locked-region and alpha protections.
- [x] Add direct canvas movement plus proportional corner resize and rotation
  handles for the selected Details layer. Optional snapping aligns the dragged
  bounding box to unlocked region bounds. Each completed gesture creates one
  undo/redo history entry; project data remains the numeric transform and the
  renderer still preserves source and atlas alpha. Shape-aware deformation and
  interactive selection among overlapping layers remain outstanding.
- [x] Integrate Details layers with the existing contour-constrained material
  mesh: opt-in conformation captures the selected region's validated sampling
  grid and contour handles, warps the detail and its mask through the same
  triangles, and clips to the region while preserving alpha and locked areas.
  The association stores a region-definition signature and fails closed if
  geometry changes. Tests cover a non-rectangular region, contour UV warp,
  independent mask, locked overlap, undo/redo, save/reopen and PNG output.
  This does not yet provide freeform deform handles on Details layers or
  shared mesh editing across linked regions.
- [x] Add a first smart-match workflow: sample mean RGB from nearby opaque,
  unlocked atlas pixels or choose a manual RGB target; adjust persisted match
  strength and 0–32 px edge feather; compare the base atlas with the live
  composite.
- [x] Extend Match Nearby with robust local median RGB, luminance spread,
  bounded per-channel lighting gradients and high-frequency luminance grain
  statistics. Contrast, lighting and grain transfer have independent,
  persisted strengths; matching is deterministic and bounded by existing
  layer/render pixel limits. Mirror Copy reflects the sampled horizontal
  lighting gradients. Tests cover each transfer independently, invalid
  profiles, deterministic rendering, project/history round trips, and exact
  atlas alpha preservation. This transfers local statistical properties; it
  is not semantic material recognition and does not synthesize grain.
- [ ] Provide editable matching of detail color, undertones, brightness,
  contrast, shading, grain, and transparency with live previews, plus
  configurable symmetry axes/linked-region mirroring, healing, cloning,
  localized blending and correction. Material-aware statistics and independent
  brightness and warm/cool undertone adjustments are available in the existing
  Details layer controls, with live preview, project persistence and undo. The
  new Brushes tab also adds size/hardness/opacity/feather-adjustable clone,
  healing, seam-paint and adaptive-stamp strokes on the base atlas, with local
  color/brightness/shading/contrast/grain matching, protected-region clipping,
  alpha preservation and undo. Brush settings persist with project/recovery;
  its target can now be the base atlas or selected Details layer. Details
  strokes map through layer placement/scale/rotation, preserve the layer image's
  alpha and mask, leave base pixels unchanged, and use layer history and
  project/recovery persistence. They also map through the saved validated
  conformation mesh back to the embedded source image, retain the mesh and
  deformation, and estimate local brush scale; changed or unmappable meshes
  fail closed. Separate transparency matching, symmetry controls and remaining
  localized correction tools are still outstanding.
- [x] Provide assisted clothing/fabric replacement with editable fold-guide
  lines, validated directional sampling-mesh deformation, contour-constrained
  fitting, source-shading preservation, original alpha, locked-region
  protection, project persistence and undo. The Clothing & Fabric tab reuses
  Smart Apply and the existing material preview/apply path; guides are authored
  by the user and do not claim to recognize garment boundaries or folds.
  Broader automatic clothing classification, armor recoloring, and cross-file
  pattern continuity remain outside this workflow.
- **Acceptance:** tests cover exact reconstruction, irregular regions,
  perspective/shape warping, transparency, multi-edge seams, wrapping,
  persistence/recovery, undo/redo, batch failures, and operation without
  optional 3D dependencies. Details acceptance also requires representative
  character, fabric and environmental workflows, layer persistence/history,
  editable matching, and offline operation without model dependencies.

#### Expanded Atlas workflow requirements

These track remaining acceptance gaps and extensions to completed mapping,
region, Details, seam, and assisted clothing work.

#### Atlas refinement and visual acceptance

These are refinements of the existing Character & Skin, Materials & Mapping,
Details, Clothing & Fabric, Seams, Alpha Protection and Workspace systems,
not replacements for their completed milestones. Share processing engines and
preserve legacy projects, history/recovery, source files, exact alpha, protected
regions, native-dialog options and offline operation. New controls require
distinct cycling Normal, Beginner and No Filter tooltips and keyboard access.

- [ ] Refine irregular/curved wrapping with interactive mesh and anchor
  placement, distortion correction, cross-region pattern continuity and live
  seam previews. Existing planar/radial/perspective and silhouette meshes,
  editable contour handles and manual seam correction are initial 2D tools,
  not general geometry-aware wrapping.
- [ ] Refine adult character clothing-to-skin replacement, complexion
  reference matching, skin detail preservation, editable anatomical
  landmarks/body templates and cross-atlas consistency. Existing complexion
  preview and template-projected landmark suggestions require user review;
  they do not recognize anatomy or guarantee visual realism.
- [ ] Build one reusable non-destructive shading/depth engine with editable
  layers, highlights/shadows, anatomical and material profiles, dodge/burn,
  contact shadows, ambient occlusion, reference transfer, existing-shading
  neutralization and relighting. Existing material/complexion shading
  preservation and Details statistical matching are partial foundations,
  not an editable shared relighting system. The first core-only increment
  provides bounded masked highlight/shadow layer rendering, clips through the
  Details renderer's unlocked/protected shapes and preserves exact alpha and
  transparent pixels. Material mapping now reuses the same shading module for
  its unchanged reference-luminance transfer. The shared renderer now also
  supports color, opacity and blend modes, with initial character and foliage
  color presets and serializable region-mask helpers. These are starting
  primitives, not automatic anatomy or material recognition. The new
  Shading & Depth inspector adds reorderable editable layers, selected-region
  snapshots, visibility, color, blending, strength, opacity and starting
  profiles. Existing canvas, material/complexion previews, reconstruction
  and workspace LODs composite shading; projects, recovery, undo/redo and
  atlas resize preserve its state. The inspector now imports matching
  single-frame grayscale PNG depth maps into the editable layer, with
  azimuth, elevation, ambient contribution and mask softness controls.
  Embedded depth maps survive project serialization and resize; directional
  pixel, protection, exact-alpha, save/reopen and undo paths are tested.
  The shading renderer is currently limited to 16,777,216 pixels (at most
  4096²); 8192² depth lighting and adaptive memory processing are not
  supported or verified. Depth painting, localized raise/lower/smoothing,
  baked height/normal export and broader relighting remain open. Material
  Mapping additionally offers an opt-in pass to reduce broad illumination
  baked into an imported texture before fitting; the adjustment is clipped by
  the existing region/protection masks and project, recovery, and material
  preset state. This is texture-space compensation, not material recognition,
  relighting, or geometry deformation; representative asset acceptance remains
  open. The focused
  shading/depth core and UI suites passed (71 tests); the broad Atlas core,
  UI, workflow, shading, material and lifecycle run passed (471 tests, eight
  existing Pillow deprecation warnings), with the focused 71-test suite
  rerun after a final inspector-density adjustment. Synthetic populated
  Atlas screenshots were inspected at 1440×900 and 960×720; the canvas remains
  prominent and the depth controls are visible at desktop size, while compact
  layouts still require inspector scrolling. This is UI/layout evidence, not
  visual-quality acceptance of real character or environmental art. Earlier
  focused UI, core and workspace regressions passed (237 plus three selected
  workflow tests before review fixes; 167 Atlas and six workspace safety tests
  afterwards). Six selected Converter/Painter/GIF tests and 80 subtests
  passed. The full workspace
  end-to-end run and a separate workspace case aborted during Qt teardown
  involving deleted QSettings. A synthetic face
  screenshot and before/after were inspected: the current effect is a global
  color tint, not verified anatomical or environmental volume. This does
  not satisfy representative rendered-quality acceptance.
- [ ] Continue that shared shading/depth engine: a selected shading layer can
  now create a flat 128-valued depth map or explicitly suggest one from source
  lightness within editable selected-region and captured-layer masks. This is
  a manual starting point, not recognition or recovered geometry. Raise,
  lower, flatten, smooth and zero-to-target gradient strokes edit the embedded
  map on the atlas canvas; a separate grayscale canvas view displays the map.
  Strokes respect selected regions, locks, layer masks and transparent atlas
  pixels. Edits use existing shading history, recovery and project state;
  encoded depth data now counts against the history budget. Fabric, masonry,
  wood, metal and terrain color-layer profiles are editable starting tints,
  not material recognition or material-specific reconstruction. Height PNG
  exports retain atlas alpha; normal PNG uses red +X, green +image-down Y,
  blue +Z and retains the original alpha. Existing destinations are not
  overwritten. Linux/offscreen real-pointer tests verify a painted map,
  locked/transparent pixels, lighting output, undo/redo, project reopening
  and PNG channel values. The integrated Atlas shading, UI, material, Details,
  brush, workflow, core and tooltip selection passed **453 tests** (eight
  existing Pillow warnings). An existing public DDS photograph was inspected
  as lit output at 1440×900 and as a depth view at 960×720, default light style,
  scale 1. This is not representative character/fabric acceptance; the compact
  inspector still requires scrolling and the source-lightness heuristic can
  produce an unrealistic tinted result. Synchronous stroke, encoding, lighting
  and export remain capped at 16,777,216 pixels; cancellation, measured
  8192² support, brush cursors/live stroke feedback, reference-based relighting,
  contact shadows, AO/cavity, edge highlights, neutralization, richer contours,
  realistic profiles and cross-tool/lifecycle requirements remain open.
  Commits `3fecb1b`, `ecfb7b3`, `ec04e0b` and `e825ede` implement this
  increment. Tests used `QT_QPA_PLATFORM=offscreen python -m pytest -q
  tests/test_texture_atlas_shading.py tests/test_texture_atlas_shading_layers.py
  tests/test_texture_atlas_shading_ui.py tests/test_texture_atlas_workflows_e2e.py
  tests/test_texture_atlas_ui.py tests/test_texture_atlas_brushes.py
  tests/test_texture_atlas_core.py tests/test_texture_atlas_material_mapping.py
  tests/test_alpha_atlas_tooltips.py tests/test_texture_atlas_details_ui.py`.
  CodeQL reported zero Python/Actions alerts and secret scans found no secrets.
  Hosted runtime and Windows runs `52187463611` and `52187463709` ended
  `action_required` with zero jobs; these are not validation results.
- [ ] Add texture-based silhouette compensation for unwanted modeled
  features using Neutralize, Blend, Repurpose, Counter-shade and Redesign.
  Support footwear, sandals, boots, sleeves/cuffs, clothing and armor edges,
  architectural protrusions and furniture; explain that texture edits cannot
  modify the actual geometry or silhouette.
- [ ] Fit reusable belts, straps, bracelets, trim, stitching, vines, pipes,
  roots and molding along editable paths and existing seams by extending
  Details, mesh conformation, Workspace and the asset library. Existing
  transformed/conformed detail layers are not yet path-following accessories.
- [ ] Extend the shared tools to brick, stone, buildings, furniture, wood,
  metal, terrain, grass, plants and foliage, including material-specific
  shading, mortar/recess depth, bevels, weathering, leaf veins, bark grooves
  and seamless terrain blending. Existing synthetic environmental workflows
  do not prove these specialized refinements or rendered quality.
- [ ] Add editable virtual height maps, raise/lower brushes, smoothing,
  bevels, directional lighting, baked shading and optional height/normal-map
  export while preserving original alpha and pixel placement. The shared
  shading workflow now provides embedded 8-bit depth editing, directional
  lighting and PNG height/normal export as described above; bevels and broader
  non-destructive relighting/acceptance remain incomplete.
- [ ] Refine fold-aware fabric replacement, weave direction, continuity,
  stitching preservation, stretch and surface shading. Existing user-authored
  fold guides do not identify garments or automatically preserve stitching.
- [ ] Improve material segmentation, region recognition and anatomical
  suggestions with manual geometry marking and optional in-game screenshot
  references. Suggestions must remain reviewable and optional 3D model
  integration must never become an offline/core dependency.
- [ ] Coordinate materials, shading, details, seams and transparency across
  multi-atlas workspaces and arbitrary LOD variants, retaining source files,
  game replacement filenames and recoverable shared history. Existing workspace
  transactions and seam graphs do not yet implement complete LOD coordination.
- [ ] Refine contextual toolbars, scalable icons, responsive inspectors,
  remembered layouts, density, visual browsing and keyboard accessibility by
  extending shared workspace components rather than creating parallel systems.
- [ ] Add representative character, clothing, footwear, building, furniture,
  masonry, terrain, foliage and multi-atlas fixtures; assess actual rendered
  quality as well as deterministic correctness, alpha/protection, undo/recovery,
  filenames and offline operation. Synthetic 2D checks alone are not visual
  acceptance or proof of arbitrary 3D projection.
- [x] Restore the Atlas tooltip-inventory regression: include the workspace
  splitter, visual batch replacement, asset-library controls and new shading
  inspector controls. All three mode cases pass, including cycling checks.

- [ ] Provide a beginner-friendly Smart Apply workflow combining automatic
  fitting, curved directional flow, intelligent wrapping, editable mesh
  suggestions and seam correction, with a reversible preview and manual
  overrides. Smart Apply now selects an unlocked region and material, suggests
  orientation and bounded curved flow, and previews before applying; it resets
  prior planar bend and reports failed flow fitting or preview rendering rather
  than claiming success. Apply is accessible near the top of the material panel,
  and the sampling grid scrolls independently so it does not widen that panel.
  The Smart Apply control has five independently authored cycling variants in
  each of the three tooltip modes and an accessible description. This is still
  a 2D heuristic, not semantic material recognition, intelligent wrapping, or
  automatic seam correction. Clothing now has a separate user-guided fold-fit
  workflow integrated with Smart Apply; representative character, creature,
  vegetation, and architectural acceptance remains open. Focused Atlas,
  material, contour, protection, Details, UI, and tooltip regressions passed
  (346 tests at that checkpoint); offscreen Smart Apply preview screenshots were captured at
  1280×720 and 1920×1080 with a synthetic atlas.
- [x] Add confidence-ranked, connected material segmentation candidates with
  adjustable sensitivity, color/alpha/edge/local-texture features, live
  candidate previews, rejection, and bounded manual include/remove corrections.
  Accepted masks become editable Material regions; locked and transparent
  pixels remain excluded and source pixels are unchanged. Confidence is a
  2D heuristic, not semantic recognition; general opaque and touching-pattern
  segmentation remains open. Eight-connectivity includes corner-touching
  pixels but does not distinguish touching objects. Do not split repeating
  internal patterns into regions by default.
- [ ] Extend general bounded detection with opaque and touching-region
  segmentation; material-aware magic-wand and smart-selection brushes.
  Reuse existing connected-color selection and region masks. Detection above
  1,048,576 pixels now runs asynchronously and preserves review candidates
  until the existing acceptance action; this does not add new opaque
  segmentation algorithms or remove the remaining full-resolution memory
  limits. Broader automatic semantic pattern segmentation remains open.
- [ ] Complete cylindrical, cross-file, and self-wrap material replacement
  with adjustable preservation of highlights, structural detail, and grain.
  Existing planar, radial, perspective, fixed-boundary and contour-constrained
  silhouette mappings include manual fold-guided directional deformation for
  clothing; source shading, transparency and atlas placement are preserved by
  the existing apply path.
- [ ] Extend named and grouped regions to linked, mirrored, coordinated edits
  across a unified multi-atlas project, with durable shared transactions,
  undo/redo, autosave and recovery. Checked-region material application now
  provides one rollback-safe cross-file transaction. A bounded adjacent
  workspace history now persists its undo/redo cursor and transaction snapshots;
  a write-ahead pending snapshot lets reopening the workspace roll back an
  interrupted material or seam commit when files still match the journal. The
  normal 1.5-second autosave refreshes this history sidecar and checkpoints
  the active member's unsaved project, region definitions and stable-ID mapping.
  Recover validates workspace identity and the saved project fingerprint before
  restoring that working copy; each prior member is already persisted when
  switching members. Versioned workspace-side links now pin source/target pairs
  to stable IDs, can mirror individual targets, and expand into the same shared
  material/texture transaction. The apply dialog previews selected outputs
  together before commit (up to 24 target thumbnails). Simultaneous unsaved
  working copies for every member remain open. The Details panel can synchronize
  either selected appearance settings or the selected layer's actual pixels
  and mask to a saved link's target regions as a separate shared transaction
  with preview. Pixel transfer crops and fits the source layer to each target
  region, applies the target's shape mask, and can create a matching layer when
  one does not exist. Atlas alpha and locked/unrelated pixels remain protected.
  Full workspace-specific layout templates save the source/selected stable-ID
  targets, per-target mirror flags and normalized perspective landmarks with
  validated material mapping controls; loading in a different workspace now
  offers explicit per-region rebinding and refuses incomplete or duplicate
  mappings.
- [x] Integrate checked-region material application into Atlas Builder across
  workspace members. Explicit atlas/region selections use planar, radial,
  perspective, fixed-mesh, or silhouette-mesh mapping; locked targets are
  protected, destination alpha and unrelated pixels are preserved, and stable
  region IDs remain valid because the transaction changes pixels only. An
  unlocked workspace region can also serve as the texture source for selected
  targets using the active mapping controls. Project writes roll back together
  on failure, while durable workspace undo/redo restores participating
  projects. Focused end-to-end tests cover multi-atlas apply and region texture
  transfer, alpha/locked-pixel preservation, process-reopen undo/redo,
  interrupted transaction recovery, external-change refusal and rollback.
- [x] Integrate queued cross-atlas seam correction into Atlas Builder. Users
  choose stable-ID region-edge pairs and edit alignment, reversal, offset/wrap,
  blend strength, color tolerance, and connected-corner behavior. Existing
  linked-edge correction is reused with locked-region and region-shape masks;
  results are committed through shared durable workspace history. The
  workspace-side links registry now also persists an editable edge graph with
  stable region IDs, edge correspondence, alignment, reversal, offset/wrap and
  corner-unification policy; reopening the dialog restores the graph. Queued
  pairs can be selected and edited without changing their stable IDs. A
  synchronized preview shows every participating atlas calculated from the
  same source snapshot before commit; cancelling leaves project pixels
  unchanged. Stale IDs and invalid edge settings fail validation.
- [x] Integrate manifest-backed multi-atlas creation and browsing in Atlas
  Builder. Users can migrate selected legacy projects into a workspace, browse
  members, verify stable region IDs, and open a chosen project. Changed
  definitions fail closed instead of silently rebinding IDs, and project
  references remain workspace-relative. Editing a member preserves IDs by
  editor region identity when members are saved or switched, including after
  reordering or adding regions; conflicting external member-file edits block
  overwrite. Explicit multi-atlas material operations now share the durable
  workspace transaction history; other member edits remain independent.
  Persistent cross-file seam graphs and their synchronized pre-commit preview
  are integrated above. Workspace-wide recovery of arbitrary simultaneous
  unsaved working copies remains open.
- [ ] Extend workspace region texture transfer with persistent correspondence
  links, persistent per-target landmark sets and reusable layout templates.
  Perspective transfers now provide a focused editor for four normalized
  landmarks per checked target; a reusable single-target perspective mapping
  template can be saved and loaded onto another target. Other mappings still
  use the shared controls. In addition to one-shot source mirroring, a bounded
  workspace-side stable-ID link registry persists directed source/target pairs
  and per-target mirroring. Linked targets join coordinated texture/material
  application and appear in a shared pre-commit preview; writes remain one
  undoable workspace transaction. Perspective layouts now persist all selected
  target landmarks and mapping controls in one validated workspace-specific
  template. It requires the same stable-ID source and target selection when
  loaded; cross-workspace rebinding is explicit and requires mapping every
  template region to the currently selected destination regions. General
  non-perspective layout capture remains open. Linked operations now support
  material/texture application and both Details appearance and pixel/mask edits.
  The integrated Character & Skin panel now reuses this reference/target/link
  flow for cross-atlas complexion texture matching instead of creating another
  workspace transaction or texture-transfer implementation.
- [x] Add durable recovery for simultaneous unsaved workspace members.
  Autosave/checkpoint records each member's workspace identity, base project
  fingerprint, region-to-stable-ID mapping, settings and image. Member
  switching checkpoints without publishing; recovery lists drafts across the
  workspace and restores one member at a time. Recovery refuses changed source
  projects and reinstates each member as dirty so the user explicitly
  publishes it. Coordinated operations refuse to overwrite participating
  non-active member drafts.
- [ ] Complete healing, cloning, seam painting, adaptive detail stamps,
  configurable symmetry and clothing/fabric replacement while retaining folds
  and shading. The Builder now has undoable clone, heal, seam-paint and adaptive
  stamp brushes over the base atlas, with adjustable size, hardness, opacity,
  feathering and local color/brightness/shading/contrast/grain adaptation.
  They also edit the selected Details layer directly; atlas-space strokes map
  through its placement, scale, and rotation, change only its embedded image,
  preserve layer alpha/mask and the base atlas, and are undoable and persisted
  with project/recovery. Conformed strokes map through the saved mesh into the
  embedded image, preserving the deformation and mesh association; stale or
  unmappable mesh data is rejected.
  Atlas strokes preserve alpha, source images, UV placement, locked regions and
  pixels outside the stroke. Configurable symmetry, clothing/material
  recognition, and fold-conformed
  replacement remain open.
- [ ] Add integrated Character & Skin workflows for complexion creation and
  reference matching, editable anatomical landmarks/body-layout presets, and
  adaptive anatomical detail libraries without assuming a model or UV layout.
  The new Character & Skin tab creates an editable RGB tone, previews and
  applies it to selected or all unlocked irregular region masks, and can retain
  source luminance variation for folds/highlights. Strength and tone persist
  in project/recovery; alpha, source images, region placement, locked overlaps
  and unrelated pixels are protected. For cross-atlas reference matching, its
  guided action reuses workspace source/target/link selection, existing mapping
  and shared durable undo. The panel now samples an alpha-weighted color from
  an unlocked selected region (excluding locked overlaps) or an offline
  reference image, and saves named local presets for color, strength and
  shading. The entire first frame of an external reference is sampled; this
  does not infer a skin mask. Details Mirror Copy supports an optional editable
  vertical atlas-space symmetry axis, project/recovery persistence, and
  undo/redo. For a conformed layer, copy is limited to one unlocked, equal-sized,
  shape-mirrored counterpart region; it updates the copied layer's region
  association while retaining its mesh, and refuses ambiguous or missing
  counterparts. The Character & Skin panel now provides
  editable named, normalized anatomical landmarks and realistic-human,
  stylized, and nonhuman starter layouts. Layouts persist in project/recovery
  and bounded JSON templates can be saved or loaded offline. A selected Details
  layer can be placed at a landmark as one undoable edit.
  A conformed layer uses the inverse saved mesh mapping and adjusts its
  sampling offset without changing that mesh; stale or unmappable points fail
  closed. A selected unlocked region can request a user-confirmed suggestion
  from a built-in layout; the confirmation lists projected atlas coordinates
  before replacing the editable landmark list. This projects a chosen
  region-relative template and does not infer anatomy from image pixels.
  Automatic image-based landmark inference, arbitrary mesh symmetry, and
  semantic anatomy remain open.
- [ ] Add selective clothing, armor and fabric replacement with fold-, contour-
  and direction-aware preservation. Existing material mapping, shading
  preservation, Details masks, mesh conformation, and adaptive brushes remain
  available as editable 2D building blocks. Fabric assets can be loaded from
  the unified catalog and reused by Smart Apply, editable contour/silhouette
  mesh and direction controls, and linked workspace material application.
  Shading preservation modulates the replacement by source luminance and
  preserves source alpha, but the workflow does not infer clothing boundaries,
  fold direction or structure and is not automatic fold-conformed replacement.
- [ ] Extend reusable material, detail, brush, mask and preset libraries with
  categories, favorites, thumbnails and offline user imports. Atlas Builder now
  provides a bounded local searchable catalog for material, fabric, complexion,
  detail, brush, mask and anatomy assets, with categories, favorites, thumbnails,
  portable JSON import/export and adapters to existing controls; importing
  assets does not modify the original source files. Existing material presets
  and project compatibility remain.
  Selective clothing/armor recognition and fold-conformed replacement, semantic
  anatomy, and broader patterned/material-aware segmentation remain open.
- [ ] Add texture-variant generation, LOD synchronization and game-texture
  export protections without silently changing source files or dimensions.
  Atlas Builder can now export bounded per-atlas LOD PNG copies at synchronized
  power-of-two halving levels, retaining normalized atlas layout and nearest-
  sampled alpha; the source and current project are unchanged, and existing
  output files are refused. Workspace Builder now exports each member's own
  rendered project image and Details overlays at the same halving levels, using
  stable-atlas-ID filenames and preflighting all paths for collisions. The
  export validates alpha-capable PNG/TGA format, a configurable maximum side
  length, and optional power-of-two dimensions; each file is staged without
  overwriting existing outputs. Source image pixels and UV placement are not
  changed. Engine-specific metadata, compression profiles, texture-variant
  policy and game-engine import validation remain open.

#### Additional cross-tool requirements

Extend and verify existing workflows rather than replacing them. Atlas Builder
remains the home for full atlas editing.

- [x] Add lossless full-channel alpha transfer from Alpha Fixer's preview to
  Alpha Painter. Painter can restore the reference channel over painted,
  enabled, unlocked zones while leaving other source pixels unchanged. Advanced
  alignment supports fit, fill, stretch, native placement, pixel offsets, and
  nearest (exact-value) or smooth resampling; a read-only difference preview
  uses the same alignment. Target output alpha, mask coverage, and highlight
  opacity remain separate concepts. Focused Painter workflow and tooltip tests
  pass (151 tests), including exact-value restoration.
- [x] Add external reference-texture loading and selective reference-alpha
  restoration in Alpha Painter. Restore-brush strokes use a separate,
  undoable coverage mask, show a coverage readout and tinted overlay, blend
  soft coverage, and restore exact reference values at full coverage. Existing
  aligned comparison uses the same placement/resampling controls as Apply;
  whole-image and batch transfer remain in Alpha Fixer. Focused Painter,
  Alpha Fixer layout, core-alpha, tooltip, and folder-transfer regressions
  passed (498 targeted UI/workflow tests plus 181 core-alpha tests).
- [x] Add reviewed batch original/replacement-folder alpha transfer in Alpha
  Fixer. Pair exact relative-path stems first, then permit only a unique exact
  basename-stem match; ambiguous pairs block output and unmatched replacements
  are skipped. Review pairs before confirmation, retain replacement paths in a
  new lossless PNG output tree, and nearest-resample original alpha. Input
  folders are unchanged. Focused folder-transfer tests cover HD resampling,
  path priority, ambiguity, and existing-output refusal.
- [ ] Complete coordinated atlas resizing to custom and proportional
  dimensions. Consistently map regions, contours, masks, mesh handles, seam
  links, detail layers and material coordinates while preserving aspect,
  silhouettes, transparency, holes and protected regions; retain source images
  and material references when feasible to avoid repeated destructive scaling.
- [ ] Make original-alpha preservation the default throughout Smart Apply,
  wrapping, replacement, Details, reconstruction and multi-atlas operations;
  offer explicitly selected replacement, combined and reference-alpha modes.
  Keep ordinary material replacement in Atlas Builder and advanced controls
  collapsed by default.
- [x] For single and batch Atlas region replacement, preserve the original
  atlas alpha channel exactly by default, including intermediate values. The
  optional collapsed alpha controls select replacement alpha, the former
  multiplicative behavior, or an external reference alpha. Locked regions
  override overlapping replacements.
  Batch replacement refuses ambiguous normalized region names rather than
  silently replacing multiple regions from one file.
- [x] Add Atlas Builder reference-alpha replacement for single and batch
  operations. The source alpha (or grayscale for alpha-less images) is aligned
  to the atlas origin and resized with explicit nearest (exact 8-bit values) or
  smooth sampling; matching dimensions are not resampled. Original atlas alpha
  remains the default. Focused tests verify low-resolution reference alpha
  transfer to a larger atlas, exact values, undo/redo and tooltip variants.
- [x] Add bounded custom/proportional atlas resizing as one undoable project
  operation. Region bounds, polygon points, run masks and contours transform
  with the atlas; detail images, masks, positions, contour handles, and
  conformation signatures are remapped; normalized material mesh coordinates
  and index-based seam links remain stable. RGB can use smooth or nearest
  sampling while atlas and detail alpha use nearest-neighbor to retain source
  values. The original source dimensions/path are retained for compatible
  resized-template reopening. Focused core, workflow, Details, mapping, and
  tooltip tests passed (312) under NumPy 2.5.5. A separate Alpha Fixer/Painter
  regression selection passed 713 tests; three unrelated legacy checks were
  excluded after failing in the full run.
- [x] Correct the NumPy 2.5.5 curved-flow suggestion regression. Nearly
  axis-aligned masks now sample their row/column centerline rather than a
  skew-sensitive PCA slab; the original curvature assertion passes unchanged.
- [x] Extend reference-alpha transfer from Alpha Fixer to Alpha Painter with
  selected-zone restoration, alignment adjustments, and a transparency-
  difference preview. Matching-size, flipped-channel exact restoration and
  unpainted-pixel preservation are covered by the Painter acceptance workflow.
- [ ] Extend original-alpha defaults consistently to Smart Apply, wrapping,
  Details, reconstruction, and multi-atlas operations; implement coordinated
  multi-atlas resizing and remaining advanced segmentation/Smart Apply work.
- [x] Begin the Alpha Painter workspace redesign with a persistent central
  canvas, compact left tool palette, contextual top actions/tool information,
  right-hand inspector, and bottom status bar. Existing widgets, editing
  handlers, shortcuts, and registered tooltip variants are retained; palette
  labels adapt for compact widths and large fonts while accessible names stay
  descriptive. The Painter workflow acceptance suite passed (67 tests), and
  the focused Painter workflow/tooltip/zone/layout selection passed (366
  tests). The updated selection passes (367 tests). Current screenshots with
  visible zone layers were visually inspected and published as GitHub
  attachments at [1280×720](https://github.com/user-attachments/assets/0701b6fd-0ec4-47e3-89ab-7d5430b39d7a)
  and [1920×1080](https://github.com/user-attachments/assets/02c64cd6-bc53-4732-9b9f-fbbfb1067f36).
- [x] Add layer-style controls for the seven UI-visible alpha zones: live mask
  thumbnails, existing zone names, visibility toggles, edit locks, grouping
  labels, and duplication into the next empty unlocked zone. Duplication copies
  both mask and alpha in one undo step; locked destinations are protected from
  drawing, clearing, paste, and bulk replacement. Groups are organizational
  only. Existing overlap behavior is explicit: lower-numbered zones win when
  saving, and hiding a layer hides only its preview overlay, not its applied
  mask. Layer interaction, Apply/visibility, lock/paste, undo, and tooltip
  regressions passed; the 367-test Painter selection includes these checks.
  Undo and redo can still restore a locked mask; locks do not freeze history.
- [x] Replace the drawing-tool glyphs with scalable, theme-aware icons and an
  optional saved-label preference; add a reversible canvas focus mode and
  larger layer mask thumbnails. A bounded selection after the last theme fixes
  passed (14 tests); a broader Painter selection passed earlier (88 tests),
  and the final canvas-focus icon correction passed a further bounded
  selection (9 tests). An existing public DDS texture was opened and painted
  in the active [Panda Dark theme at 1280×720](https://github.com/user-attachments/assets/0db9dc62-9bb5-4182-8a1e-ab511fd6cfda)
  and [Panda Light at 1920×1080](https://github.com/user-attachments/assets/d2a0b161-5ca6-4e8f-806e-32e3a7f6c845);
  both offscreen screenshots were inspected. The updated 1280×720 inspector
  and open contextual settings menu were captured and visually inspected at
  [inspector](https://github.com/user-attachments/assets/d3d056af-eec9-4289-8e1c-ad2de3fed34a)
  and [tool settings](https://github.com/user-attachments/assets/1b58b590-f46d-4ba2-b4be-48c86d680049).
- [x] Organize the Alpha Painter inspector into Zones, Clipboard, Saved
  Masks/Layouts, and View tabs, with active-zone alpha controls pinned above
  the tabs. Move brush/eraser sizing, edge snapping, and tool labels to the
  contextual top-toolbar menu. Replace unsupported zoom glyphs with scalable
  theme-aware icons; preserve separate cycling tooltip variants across the
  supported modes. The full Painter regression selection passes (375 tests).
- [x] Persist single-zone masks and complete layouts, including slot names,
  per-zone alpha values, and slot ordering, in a versioned per-user store.
  Reads validate metadata, dimensions, compressed data, collection bounds, and
  aggregate storage limits before replacing initialized slot state; writes are
  atomic. Malformed stores are ignored without partial restoration.
- [x] Separate per-zone output enablement and explicit overlap priority from
  preview visibility and edit locks. Legacy output remains unchanged by
  default; disabled zones are omitted from Apply, and priority is persisted
  independently. Alpha values appear in layer rows. Focused Painter workflow
  and tooltip regressions passed (82 tests).
- [x] Safely support expandable zones with persisted stable IDs while keeping
  the original seven-zone layout and ordering intact. Dynamic zones append
  without renumbering legacy zones; compact selectors retain theme-aware labels.
- [x] Remember the selected inspector tab, panel splitter sizes, and advanced
  reference-alpha state when restoring the Alpha Painter workspace.
- [ ] Complete simple/advanced and canvas-only workspaces, customizable
  shortcuts, clipboard/layout interoperability, and compatible workspace
  principles for Atlas Builder.
- [x] Add opt-in transparent-edge RGB bleed to Alpha Fixer preview and batch
  processing. It fills fully transparent RGB up to a configurable radius while
  preserving alpha and all visible-pixel colors.
- [x] Import a selected channel from a reference image into any RGBA channel,
  resize the reference channel to fit, swap image channels, and export any
  original or adjusted channel as grayscale. Preview and batch processing use
  the same operations; source images remain unchanged.
- [ ] Extend Alpha Fixer and RGBA Adjuster's existing alpha-zone clipboard
  where necessary for lossless full-channel gradients, adjusted previews and
  higher-resolution replacements. Alpha difference preview and reviewed
  original/replacement folder transfer are also implemented; preserve existing
  batch and Painter handoffs.
- [x] Improve Selective Alpha brushes with adjustable hardness, opacity, flow,
  feathering, gradient painting, symmetry and restoration of original alpha.
  Preserve and improve the existing zone clipboard, slots, selections and
  paste workflows instead of introducing a competing clipboard. Brush
  dynamics/presets, gradients, symmetry, restoration and advanced refinement
  are implemented; the external reference-alpha workflow is documented above.
- [x] Add persisted 0–10 path stabilization for freehand brush and eraser
  strokes in contextual Tool settings, defaulting to direct pointer tracking.
  Completed strokes now refresh active-zone geometric coverage immediately,
  while intermediate drag updates remain coalesced; undo/redo, persistence,
  tooltip-mode, accessibility, and exact output-alpha regressions pass.
- [x] Add freehand/eraser brush hardness, opacity, flow, spacing and feather
  controls with built-in and reusable named presets. Soft coverage is previewed
  distinctly from target zone alpha and overlay opacity, and partially covered
  pixels blend from source alpha toward the exact zone target on Apply. Preserve
  v1 saved-slot binary masks through migration; current slots store v2 coverage.
  Undo/redo and clipboard/layout paths retain soft coverage.
- [x] Add linear and radial coverage gradients with live endpoint/radius
  adjustment, coverage-strength previews, exact source-to-target alpha blending,
  and single-step undo/redo. Add Off/Horizontal/Vertical/Both symmetry for
  brush, eraser, restoration, and gradients; add an undoable Restore Alpha brush
  that clears coverage across unlocked zones while respecting locks. Edge
  refinement now exposes persisted search radius and strength threshold in the
  contextual tool settings. New Painter controls have independent cycling
  variants in Normal, Beginner, and No Filter modes. Validation:
  `python -m pytest -q tests/test_painter*.py` (387 passed) and
  `python -m pytest -q tests/test_settings_acceptance.py
  tests/test_theme_settings_regressions.py` (645 passed). Post-commit gradient
  handle editing, broader Atlas work, CodeQL, and
  whole-application release validation remain incomplete.
- [x] Add ordered Converter recipes for resize, alpha transfer, channel
  copy/swap, transparent-edge cleanup, and final-format selection. Named
  presets are remembered and support visual editing, import/export, and the
  existing Before/After preview where references are resolvable. Recipe work
  uses ConverterWorker, Alpha Fixer's channel/edge/alpha processors, atomic
  staged publication, folder-preserving output routing, and existing
  metadata/format-specific options.
  Pixel recipes on TIFF-to-TIFF are explicitly rejected to retain every page.
- [x] Add explicit overwrite/skip/keep-both collision choices and avoid
  rewriting byte-identical output. The Converter also already provides
  detailed failure reports and failed-file retry; Alpha Fixer's reviewed
  original/replacement folder transfer preserves the replacement tree.
- [x] Add reviewed per-file original/replacement pairing to Converter recipe
  alpha transfer, rejecting missing or ambiguous matches and preserving the
  source folder structure. Folder-reference previews resolve the selected file
  with the same saved source root and recipe used for batch matching; preview
  does not replace the explicit per-batch match review.
- [ ] Add resumable persisted Converter batch jobs with safe restart and
  changed-input detection. Journaling and restart reconciliation now support
  Windows using flushed journal/output data and write-through atomic
  `MoveFileExW` publication. Selected GIF frames are staged durably beside the
  journal; both extracted frames and their original GIF are fingerprinted, and
  cache files remain while a job is resumable. Linux journal/worker/atomic,
  Converter, and interrupted-GIF recovery tests passed (335 passed, 3 skipped,
  2,653 subtests). The subsequent native Windows recovery step exposed
  read-only-descriptor `fsync` failures; the descriptor now opens read/write
  and the focused atomic/recovery tests pass locally. Native Windows
  confirmation remains pending approval of the follow-up workflow. Non-
  cooperating writers can still race a final overwrite after the journal's
  last destination check; changed inputs and ambiguous restart states fail
  closed.
- [x] Extend GIF Builder with onion-skin loop-boundary preview, duplicate,
  reverse, ping-pong, and multi-frame timing adjustments. Support animated WebP
  and APNG import/export with timing and transparency validation; encoders that
  alter frames or timing are rejected rather than silently changing the result.
- [x] Add GIF Builder sprite-sheet slicing and PNG export, preserving alpha and
  using the existing frame history and background export flow. Sprite sheets
  do not retain frame timing.
- [x] Add a single-play animation setting for GIF, WebP, and APNG; preserve
  zero-as-infinite and positive repeat counts, with explicit history/tooltip
  semantics.
- [x] Improve Video Builder workflows with current-frame and trimmed clip
  sequence PNG extraction, centered crop, rotation, and flips. Transforms are
  project-persisted and apply consistently to preview, export, and extraction;
  PNG retains full alpha, GIF binary transparency, and MP4 remains opaque.
  Existing image/GIF-to-GIF or video-to-GIF/MP4 conversion, zoomable/
  reorderable timeline, saved export presets, and incremental rendering remain
  supported. Video Builder also streams animated WebP and APNG through FFmpeg;
  finalization rejects encoder errors and checks output metadata.
- [x] Extend named Video export presets to persist transform settings and
  validate timeline responsiveness with large-media projects. Presets save and
  restore transforms; legacy presets default to no transforms. The combined
  Video suite now passes (498 passed, 12 skipped, 7 subtests), including the
  3,000-frame random-seek acceptance and a synthetic 128-clip preview scrub
  that holds only the current reader. This rerun verifies the previously
  reported compact/high-font layout failures no longer reproduce. Native
  Windows/DPI execution and whole-repository stability remain separate gates.
- [x] Transfer Alpha Fixer's adjusted preview directly into Texture Atlas
  Builder as a detached RGBA image, preserving dimensions and source pixels;
  continue to use existing in-memory handoffs in the other inspected paths.

#### Later optional stages

- [ ] Evaluate normal, height and roughness map generation, optional offline
  intelligent image processing, and optional 3D/UV visualization after the
  core workflows. None may require a model, dedicated GPU, network connection
  or optional 3D dependency for normal offline 2D use.

### 3. Theme and effects behavior

- [x] Keep a disabled noodle cursor trail stopped when settings are applied,
  retaining the chosen style for the next enable. Main and child overlay
  regressions passed in the trail settings suite (14 tests).
- [x] Centralize main/dialog/child mouse-trail color and style resolution.
  Manual mode uses the saved custom color; theme mode uses explicit theme
  values or the same legacy fallback/style mapping in every window. Both
  overlay paths passed manual and theme-mode resolver cases (6); related theme
  trail regressions passed (8). This does not complete effect ownership,
  Off/Theme/Custom auditing, or reproduce the referenced screenshots.
- [x] Restore the cursor-trail appearance resolver at module scope; its new
  isolated regression passed (1 test, reported separately). Visual trail
  rendering and the broader effects audit remain open.
- [x] Render emoji cursor trails using the configured custom color instead of
  the platform emoji's white/default glyph color. Cache tinted glyph images
  and invalidate that cache when the configured color changes. The focused
  rendered-pixel and cache-invalidation regression passed (1 test).
- [x] Default optional button-press animation to off while retaining an
  explicitly saved opt-in. The disk-backed default/preservation test passed,
  as did the updated main-window fallback contract test.
- [x] Add direct runtime flock-precedence acceptance for Panda Dark: theme
  flock mode disables flock when the theme defines no `_flock`, while manual
  mode keeps the explicitly selected bats style. The background-style suite
  passed (16 tests). The reported screenshots were unavailable, so this does
  not establish visual reproduction or resolve the broader effect audit.
- [x] Separate background-flock ownership from banner-animation ownership.
  Previously, starting background flock marked the banner animation active,
  so disabling background flock could leave the shared emitter running. The
  corrected lifecycle stops the emitter and removes only its owned particles,
  preserving unrelated click particles and an independently enabled banner.
  Background-style regressions passed (18), MainWindow lifecycle passed (18),
  and theme-effect mapping checks passed (7).
- [x] Track ownership of background blood/water drips and clear their
  particles immediately when disabled or when the drip type changes, without
  removing unrelated particles or interrupting active hold effects.
  Background-style regressions passed (21 tests). Other effect categories and
  multi-window/DPI acceptance remain open.
- [x] Add independent Off, Use Theme, and Custom selectors across the
  theme-controlled Settings components: click/hold effects, drips, flocks,
  ambience, notifications, mouse trails, cursors, sounds, button/banner
  animations, and backgrounds. Selectors retain each component's existing saved
  style while disabled or theme-driven, apply changes live, and preserve modes
  across theme switches. Notification overlays now have an individual reset.
  All three tooltip modes have distinct, component-specific cycling variants.
  Focused mode, reset, persistence, and tooltip tests passed (51); background
  lifecycle/ownership regressions passed (26), as did mouse-trail regressions
  (9). The focused Settings/theme/effects/tooltip selection passed (847).
- [ ] Inventory built-in/unlockable themes, achievements, effects, animation,
  sounds, and custom settings before changing resolution or lifecycle behavior.
- [x] Resolve flock, drip, and ambient metadata consistently for every preset
  and unlockable theme. Matrix coverage verifies missing metadata disables the
  effect and saved manual styles remain unchanged; Mermaid-to-Panda Dark
  switching clears the old flock/drip/ambient timers. Main and Settings
  overlays share the same resolver.
- [x] Resolve the Panda Dark discrepancy: Use Theme flock is absent because
  Panda Dark declares no `_flock`; its bamboo animation is a separate themed
  ambient effect. Regression coverage verifies no bats leak into Panda Dark
  and the ambient remains independently active.
- [x] Enforce master Off for the startup splash, dismiss existing notifications
  when overlays or master effects are disabled, and reposition/clamp toasts
  when the parent moves or resizes.
- [x] Prevent the button abduct mode from starting the competing shatter
  geometry/visibility animation; retain only its particle burst.
- [ ] Inventory remaining achievements, sound effects, button/banner
  animation, cursors, welcome screens, and custom themes across all windows;
  the metadata matrix above does not establish end-to-end visual or DPI
  acceptance for those categories.
- [ ] Audit colors, backgrounds, button styles, click/hold effects, press
  animation, ambience, flocks, drips, cursors/trails, banners, SVG animation,
  welcome/splash screens, notifications, and sounds across themes and windows.
- [x] Standardize independent Off, Use Theme, and Custom resolution where
  appropriate. Off wins; Theme and Custom cannot both apply; missing theme
  configuration cannot inherit stale effects; switching themes cannot enable a
  disabled effect. Turning an effect off immediately stops it and clears
  existing particles/animations. Focused Settings persistence/mode/tooltip,
  master-Off, theme-matrix, and lifecycle regressions passed in this pass
  (866 tests across the Settings, theme/effect, and lifecycle suites).
- [x] Share effect resolution for the main-window and Settings-dialog overlays,
  including click/hold, drip, flock, and ambient precedence.
- [ ] Complete the wider audit of render layers, event routing, coordinate/DPI
  mapping, and cleanup for all overlays. Decorative effects must not overlap
  controls/canvases/previews or enter exported files.
- [x] Reproduce and fix the reported Panda Dark bamboo/bat flock discrepancy
  by unifying both overlay resolvers and verifying bamboo ambient separately.
- [ ] Verify multi-window positions, colors, clipping, DPI scaling, and
  immediate disable for all effects; cursor-trail tint has focused pixel
  coverage, but full cross-monitor acceptance remains open.
- **Verified in this pass:** 198 effect-mode/background-style tests, 647
  Settings persistence/reset/tooltip tests, 21 lifecycle/restoration tests,
  9 trail tests, 2 button-animation tests, and 2 splash-Off tests passed.
  Coverage includes the built-in/unlockable flock, drip, and ambient metadata
  matrix, Panda Dark, a Mermaid-to-Panda theme switch, notification cleanup,
  and shared main/dialog overlay resolution. The remaining cross-category
  visual, DPI, and multi-window acceptance is still open.

### 4. Settings and customization redesign

- [x] Add settings search, individual resets, a saved-value-preserving
  visual-effects override, clearer checkbox states, and compact footer
  improvements. After the final search changes, settings acceptance passed
  (44 tests), as did selected layout/background cases (140 tests).
  Search now also scrolls the first matching group into view without changing
  preferences; focused search acceptance passed (21 tests).
  The master effects control is now included in category search, and hidden
  categories are excluded from search results. Settings acceptance, tooltip,
  and checkbox-state tests passed (62 tests). The wider redesign remains open.
  Settings tooltip cycling now includes distinct variants for 42 keys; focused
  tooltip checks passed (66). Other registered controls still need an audit.
  Background-style/lifecycle regressions passed (39 tests) before the final
  search changes. Earlier, broader tooltip/theme settings (641 tests) and
  settings/trail/live-restoration (51 tests) passed before later edits; they
  need rerunning on the final state. This is not a complete theme/effect audit.
- [x] Keep Settings organized into compact, categorized Theme, General, Sound,
  and Effects pages with scrollable content and reachable footer actions.
  Replacing paired enable/theme checkboxes with one mode selector reduces
  control clutter without removing customization options. Explicit sound-tab
  keyboard order and compact screen/font coverage passed in the focused
  Settings/theme/effects regression run (847 tests).
- [x] Make checkbox checked/unchecked/disabled/hover/focus states visually
  distinct across built-in, unlockable, and a custom theme. Contrast-aware
  painted indicators update on live theme changes; focused visual/keyboard
  coverage passed (3 tests), and the preference remains unchanged by theme
  updates. Custom image backgrounds cannot guarantee indicator contrast.
- [x] Clearly distinguish Off, saved Custom, and theme-provided modes for
  theme-controlled components. Feature-specific controls remain hidden when
  disabled; existing custom style preferences are retained.
- [x] Provide searchable settings, category-specific resets (including
  achievement notifications), live effect previews/application, and a
  saved-value-preserving master disable-effects control.
- [x] Preserve automatic saving, immediate application, and preference-backup
  compatibility. Export/import and legacy-value regressions passed as part of
  the focused Settings acceptance suite (847 tests total).
- **Acceptance:** compact/large-font layouts and all themes retain reachable,
  legible controls; search/reset/previews/master-off work; backup round trips
  preserve existing custom preferences.

### 5. Tooltip coverage and mode resolution

- [x] Clarify Converter's Preserve Metadata tooltip in Normal, Beginner, and
  No Filter, covering supported output formats, page-1 preview/output behavior,
  multipage TIFF-to-TIFF, and unsupported private TIFF fidelity. Two registry
  regressions passed. Thirteen previously unregistered Converter controls now
  have explicit Normal, Beginner, and No Filter variants, including important
  mode limitations; focused Converter tooltip and manager tests passed
  (56 tests, 132 subtests). Tooltips for other tools still need a complete
  inventory.
- [x] Apply Settings tooltip-mode changes immediately, including Off, while
  retaining the debounced general refresh. Changing or resetting the mode
  dismisses the old tooltip. Settings acceptance and tooltip live-style tests
  passed (96 tests); selected tooltip and preference-flush regressions passed
  (59 tests). Full control coverage remains unaudited.
- [x] Preserve a useful accessible description for registered controls without
  explicit descriptions when tooltip popups are disabled. Re-registering a
  widget updates generated descriptions without overwriting explicit ones.
  Tooltip manager tests passed (50), UI manager checks passed (22 tests and 68
  subtests), and tooltip settings regressions passed (4). This does not
  establish complete control inventory or runtime mode coverage.
- [x] Expose the simplified wording mode as **Beginner** and map legacy
  `Dumbed Down` preferences to it without changing their saved tooltip content.
  Focused tooltip-manager tests passed (41) and tooltip settings regressions
  passed (4). After correcting the stale Painter claims below, tooltip tests
  passed across the manager/settings suites (45) and selected UI component
  checks (29 tests, 1,665 subtests); full registry-wide coverage remains open.
- [x] Repair outdated Painter zone-clipboard tooltip claims across Normal,
  Beginner, and No Filter, including the one-zone clipboard limit and
  replacement/add-coverage behavior. The focused content acceptance case
  passed (1 test, 1,597 subtests), and the broader selected tooltip checks
  passed as noted above; the full tooltip audit remains open.
- [x] Clarify Alpha Painter active-zone alpha behavior in all three tooltip
  modes: where masks overlap, lower-numbered zones take priority when saving.
  The focused tooltip, live-mode, and core command passed (11 tests); this
  documents existing processor behavior without changing rendering.
- [x] Complete three-mode variants for all 35 registered Alpha Adjuster
  controls and verify runtime mode resolution for ten existing Atlas
  contextual-help controls. Correct preview-alpha wording so it does not claim
  to predict processing results, and clarify opaque RGB atlas detection.
  Focused tooltip checks passed (60 tests); the Alpha/Atlas UI/tooltip selection
  passed (130 tests). Atlas controls without existing contextual help and the
  broader app-wide tooltip audit remain open.
- [x] Audit GIF Builder's 23 registered controls across Normal, Beginner, and
  No Filter. Clarify per-frame versus global delay, supported source delays,
  video-stream import confirmation, export resize bounds, preview timing,
  shortcut customization, and GIF's binary alpha cutoff. The focused command
  `QT_QPA_PLATFORM=offscreen PYTHONDONTWRITEBYTECODE=1 python -m pytest -q
  -p no:cacheprovider tests/test_gif_builder_tooltips.py
  tests/test_tooltip_manager_live_style.py
  tests/test_gif_undo_redo.py::test_reorder_buttons_register_distinct_mode_aware_tooltips
  tests/test_gif_tiff_import.py -k 'tooltip or stream'` passed (62 tests,
  22 deselected). Some controls share broad tooltip keys; Undo/Redo and
  diagnostics still lack dedicated registrations.
- [x] Add mode-aware registrations for Video Builder's timeline clearing,
  import diagnostics, preview-audio controls, and export presets. Dynamic
  Undo/Redo descriptions now remain accessible without replacing registered
  tooltip-mode content. Registered Video and project controls were tested at
  runtime in all three modes (5 focused tests); an additional tooltip-manager
  registry check passed (1 test, 636 deselected). Other tools and unregistered
  video controls still require a complete inventory.
- [x] Register Settings search, theme/background override, effects, sound-file,
  cursor, layout, reset, close, and Settings-tab controls with complete
  Normal/Beginner/No Filter wording. Recovery/reset copy now explains what is
  restored and what is retained. The focused Settings tooltip/live-style suite
  passed (60 tests). A broader run reported 105 passed, 3 failed; two
  assertions were fixed but the broader run was not repeated, and
  `test_custom_background_preview_animates_video_files` remains blocked by
  missing `imageio`. Legacy tooltip variants are not all individually audited.
- [x] Audit Selective Alpha Painter's 43 registered tooltip keys. Correct
  Normal, Beginner, and No Filter wording for Save, zone alpha, erasing, edge
  snapping, and the Line brush-size control; registry completeness and runtime
  resolution passed (9 focused tests). Existing processing behavior is
  unchanged.
- [x] Inventory Atlas Builder contextual help across file/project actions,
  detection, selection, region metadata and geometry, extraction/replacement,
  material presets/mapping/mesh controls, seam links, wrapping, tiling, and
  reconstruction. Registered controls and viewports resolve all three modes,
  including Off-mode behavior. The focused Atlas selection passed 62 tests
  (17 tooltip, 30 Atlas UI, 15 material-mapping UI).
- [x] Replace generic fallback copy for 25 registered controls with all three
  variants, reject missing or incomplete registered keys, normalize invalid
  modes, and dismiss stale tooltips on mode change. Tooltip coverage and
  settings-focused checks passed (66 tests, 68 subtests). A concurrent broad
  tooltip/theme run reported five settings layout/hint-count failures. Later
  settings-focused runs passed (44 acceptance and 140 layout/background tests).
  The current-state theme/settings/effects/trail selection passed (630 tests),
  but it was not the exact broad run that reported 633 passes and five settings
  failures; that exact failing suite still needs rerunning.
- [x] Route dynamic context-menu actions through the mode-aware registry for
  Alpha Fixer, Selective Alpha, GIF Builder, preview-copy, and MainWindow help
  and shortcut menus. Preserve generated Video Builder import diagnostics and
  seconds-based timing detail alongside each selected mode's registered help.
  The combined tooltip/menu regressions passed (240 tests); the inventory below
  remains the source of truth for unreviewed controls.
- [x] Add opt-in screenshot capture through `UI_ACCEPTANCE_SCREENSHOT_DIR` for
  compact tool workspaces and GIF/Video Builder desktop layouts. Captures were
  inspected at 480×400 and 640×480 with Panda Dark/Light and 13px/24px fonts,
  and at 1280×720 and 1920×1080 with both themes and 11px/18px fonts. Settings,
  theme, and compact-layout regressions passed (723 tests); Atlas compact
  screenshots passed at both target sizes.
- [x] Inventory supported public controls in the initial live widget trees
  across all six tools. Every control has a registered mode-aware tooltip or
  explicit accessible help; buttons also have visible text or an accessible
  name. Dynamic menus and dialogs remain covered by their focused regressions.
- [x] Use a centralized registry with stable identifiers and complete variants
  for Normal, Beginner, and No Filter. Preserve existing useful content and
  personality; No Filter remains funny/sarcastic and functionally accurate.
- [x] Update existing and newly created widgets immediately when the mode
  changes. Missing variants must be surfaced and filled, never silently
  replaced with Normal.
- [x] Keep tooltip-off behavior and accessibility names usable independently
  of tooltip visibility.
- **Acceptance:** registry completeness and mode-resolution tests cover every
  registered control class, all three modes, runtime mode changes, and dynamic
  widget creation.
- **Latest tooltip inventory checkpoint:** expanded registrations for
  previously uncovered status, capability, and secondary-action controls in
  Alpha Fixer, Converter, Painter, GIF Builder, Video Builder, and History.
  The registry has 583 keys, with at least two unique variants per public mode
  and distinct variant lists across modes. The cross-tool tooltip selection
  passed (291 tests, 2,432 subtests); theme/compact Settings regressions passed
  (127), and representative Alpha/Atlas and Painter screenshots passed (4).
  Registered-key coverage does not establish that every meaningful control
  across every tool has been inventoried; the broader inventory and
  application-wide consistency checklist items above and below remain open.
- **Runtime-control follow-up:** compared the shared Video, GIF, and Painter
  widget registrations with the live controls. Reused Video/GIF registry keys
  now retain per-control contextual help and accessible descriptions without
  adding tooltip keys. Painter's dynamic all-zone toggle now selects the
  existing Show All or Hide All registry key that matches its current action.
  The all-tool tooltip selection passed (292 tests, 2,432 subtests), including
  all three public modes and Off; GIF/Video layout acceptance passed (43).
  The all-tool inventory remains open until the remaining meaningful controls
  are reviewed individually.
- **Final tooltip inventory:** added mode-aware help for Atlas detail-layer
  actions/settings and contour sampling controls, Video section toggles, and
  GIF/Video diagnostics. The six-tool live-widget inventory acceptance test
  passed with the focused tooltip suites (132 tests, 162 subtests).

### 6. Application-wide UI consistency

- [x] Make History's clear-action accessible description and Alpha Fixer
  timestamp tooltip use consistent tool names. History UI regressions passed
  (26 tests); the broader naming and accessibility audit remains open.
- [x] Add explicit accessible names to Converter file/folder/clear/browse
  actions and GIF Builder add/remove/clear/export actions. Converter layout
  passed (46 tests); GIF layout and Video accessibility checks passed
  (16 tests), and cross-builder action checks passed (3 tests). Video's
  primary actions and Painter workflow/slot actions already had names.
  Complete application-wide accessibility and consistency review remains open.
- [x] Make Atlas Builder action rows horizontally scrollable instead of letting
  long toolbar labels force the entire window wider than the requested size.
  Screenshot acceptance now asserts the captured Atlas window matches its
  requested 480×400 and 640×480 dimensions.
- [x] Add a software-verifiable live-widget audit across all six tools for
  tooltip/accessibility coverage and named buttons. The focused tooltip suites
  passed (132 tests, 162 subtests).
- [x] Begin a shared visual file-selection browser in Alpha Fixer and
  Converter. The initial picker reuses the existing queue's bounded lazy
  thumbnails, preview decoder, and current per-tool import path; it offers
  thumbnail/list/detail views, metadata, filters, favorites, remembered
  locations, and multi-selection while retaining native dialogs. Regression
  coverage verifies selection across views and filters, stale-preview
  invalidation, favorite restoration, tooltip modes, and native-dialog use.
- [x] Extend the existing Atlas searchable thumbnail/favorites catalog through
  the shared visual browser, including catalog filtering, image metadata,
  original/replacement comparison, and synchronized divider/zoom/pan. Atlas
  catalog choices require explicit confirmation and use the existing apply
  path. Alpha Painter's existing confirmation-based handoff into Atlas remains
  intact; other tools continue to route selections through their established
  loaders. Shared-browser, Atlas UI/library, handoff, and Converter layout
  regressions passed together (136 tests).
- [x] Improve Atlas import/export dialogs and shared-browser navigation: Atlas
  dialogs retain their last-used directory and the source-derived export
  filename; the visual browser supports Back/Forward, metadata filtering,
  multi-selection, asynchronous previews, and native dialogs. Compound Atlas
  asset extensions are filtered correctly.
- [x] Resolve the compact Converter queue visibility failure through
  responsive reflow. The strict 480×400 and wide-layout regression passed
  without weakening its visible-row or queue-before-Output assertions.
- [ ] Apply filename and directory preservation consistently to remaining
  tool-specific import/export dialogs, preserving each tool's native options
  and collision-safety behavior.
- [x] Add remembered, independently oriented splitter proportions and
  collapsible, accessible panel dividers across Alpha Fixer, Converter, Alpha
  Painter, GIF Builder, Video Builder, and Texture Atlas Builder. New layout
  preferences use a shared helper and distinct per-tool keys; Painter and
  Video retain their existing workspace-size persistence. Splitter handles
  have accessible names/descriptions and cycling tooltip variants in Normal,
  Beginner, and No Filter modes. Focused six-tool workspace, accessibility,
  and tooltip suites passed (430 tests).
- [x] Diagnose the three native Windows Qt failures in
  [run 52065121070](https://github.com/JosephsDeadish/Alpha-Fixer-and-File-Converter-/actions/runs/52065121070).
  Each DPI job stopped immediately after the same GIF native-drag test was
  skipped, without a pytest failure summary; the matching focused offscreen
  reproduction aborted during fixture teardown. The shared cause was an
  unowned zero-delay splitter-restore callback outliving its splitter. The
  restore now uses a splitter-owned timer, with a regression for destruction
  before the event loop runs. The workflow's native Qt selection passed locally
  offscreen (133 passed, 1 skipped); native Windows confirmation remains
  pending.
- [x] Make Alpha Fixer and Converter queue summaries contextual to multi-select:
  the selected count appears while items are selected and clears on deselection.
  Existing list context-menu actions, queue behavior, and compact-layout
  assertions remain intact; focused queue tests passed (4 tests).
- [x] Extend the contextual selection count to GIF Builder's multi-select frame
  queue, preserving its existing reorder and edit actions. The frame summary
  and cross-tool status now report selected frames and clear that context on
  deselection; the compact frame header retains its existing width. Focused
  dependency/environment/GIF layout regressions passed (44 tests), and adjacent
  GIF lifecycle plus Alpha/Converter layout suites passed (105 tests).
- [ ] Continue contextual-toolbar and control-placement work across tools,
  using their existing tool-specific action rows and Painter's scalable vector
  icon engine; reduce scrolling without forcing identical layouts or replacing
  theme/customization systems. Improve batch queue presentation beyond the
  verified compact Converter placement and selection summaries.
- [ ] Add a visual theme gallery, live customization, density choices, and
  named customization profiles by extending existing built-in/custom theme
  editing and live theme application; preserve current themes and saved
  preferences.
- [ ] Provide a cross-tool batch overview with consistent progress, recovery
  controls, and actionable errors, reusing Converter's journal, collision
  policy, reports, and retry behavior rather than replacing its job model.
- [ ] Add a searchable command palette and improve shortcut/context-menu
  discovery by surfacing existing actions and undo histories; retain each
  tool's current shortcuts, undo/redo semantics, and context actions.
- **Scope note:** Remaining proposals build on existing Atlas asset browsing,
  per-tool dialogs, splitters/layout persistence, theme editing, Converter
  recovery, shortcuts, and undo systems instead of duplicating them. The
  shared file-selection browser is an initial implementation; the Atlas
  catalog and cross-tool handoff expansion remain open.
- **Release gates:** macOS FFmpeg/ffprobe checks passed in both hosted package
  modes at `9eabdc4`; subsequent changes still require release validation.
  Packaged GUI acceptance remains a separate requirement across supported
  platforms, and the intermittent Ubuntu onefile hang remains undiagnosed.
- [ ] Complete the remaining cross-tool review of naming, terminology,
  capitalization, icon consistency, shortcuts/shared actions, sizing, spacing,
  selection states, toolbars, dialogs, errors, and empty states.
- [ ] Reuse shared theme-aware components where this preserves each tool's
  workflow; ensure all themes retain readable text, recognizable icons, and
  clear interaction states.
- **Acceptance:** shared conventions have focused tests and per-tool review;
  no unnecessary workflow redesign or feature removal.
- **Manual hardware acceptance requiring user testing:** on a physical
  multi-monitor system with different display scaling factors, move the main
  window and floating tool/settings dialogs between monitors and check
  reflow, clipping, focus, and tooltip placement. Verify cursor trails,
  banners, notifications, and other window-bound effects remain on the correct
  display and are cleaned up when windows move or close; offscreen screenshots
  cannot validate monitor-local DPI transitions or physical edge behavior.

### 7. FORMATOMANCER 3.0 branding and compatibility

- [x] Centralize the 3.0.0 version, base application name, and `FORMATOMANCER
  3.0` display name; apply the display name to the main window, About panel,
  splash, theme-banner fallback, restored tool titles, and welcome heading.
  Focused branding/theme/UI tests passed (10 tests) and updated modules compiled.
  This does not complete documentation, packaging, Windows metadata, or legacy
  data migration. Validation on commit `518e3a2`: secret scan found no secrets,
  CodeQL found 0 alerts, and focused commands passed:
  `pytest tests/test_converter.py -k app_name` (1 passed),
  `pytest tests/test_ui_components.py -k 'get_theme_banner_fallback or unknown_theme_returns_single_frame or tutorial_step_starts_at_top_after_scrolling'`
  (3 passed), and
  `pytest tests/test_batch_builder_ux_regressions.py::test_real_completion_feedback`
  (6 passed). Windows validation remains open; PR build run 51448666005 was
  `action_required`, pre-branding dispatched run 51448328831 completed
  successfully, and run 51449850515 was building commit `518e3a2` before the
  flock lifecycle change, so it is not current validation for that change.
- [x] Make both PyInstaller specs derive the executable and bundle name from
  `APP_INTERNAL_NAME`, update build scripts/workflows and user-facing build
  instructions to FORMATOMANCER, and add spec-name acceptance assertions. The
  focused packaging contract checks passed (4 distinct tests); Bash syntax and both
  spec files compiled. This is not yet a Windows package verification, and
  legacy user-data paths remain unchanged pending migration work.
- [x] Make packaged-validation executable discovery derive folder, one-file,
  macOS app, and Linux targets from `APP_INTERNAL_NAME`; update the verifier's
  user-facing package description. Focused platform/path and validation-profile
  checks passed (7 tests). This does not substitute for packaged executable
  verification.
- [x] Centralize the legacy per-user folder and settings filename identifier
  without changing existing paths or stored preferences. App-path compatibility
  and frozen settings/log fallback tests passed (3 tests); migration to any new
  storage identifier remains open.
- [x] Verify branded SettingsManager startup can reopen and update a legacy
  `AlphaFixerConverter.ini` without dropping an existing preference, unlock
  flag, or saved-theme record. The focused read/write/reload regression passed
  (the full application-path test class passed, 3 tests). This is compatibility
  by retaining the established storage path, not a migration of separate
  project, history, backup, or portable-folder data; those remain part of the
  migration audit below.
- [x] Use the current display name in the single-instance notice and supply
  centrally derived Windows version information to both PyInstaller specs.
  Packaging/branding tests passed (31 tests), including serialization of the
  version resource and both lock outcomes. The legacy lock path is unchanged
  so old and new builds still prevent concurrent instances. Actual Windows
  executable metadata and packaged builds remain unverified.
- [ ] Verify both Windows package variants emit `FORMATOMANCER.exe`; finish
  consistent branding across remaining app surfaces and Windows metadata.
- [ ] Audit window titles, splash/welcome/About, notifications, banners,
  settings, tooltips, documentation/README, executable names, build
  specifications, Windows metadata, archives, and release workflows.
- [x] Retain the former name only for required compatibility or historical
  documentation. Keep existing settings/history and recovery paths, reuse or
  non-destructively copy sibling portable preferences, and leave supported
  project formats/readers unchanged. Regression coverage verifies preferences,
  history, themes/unlocks, the legacy Qt app-data directory, and writable and
  read-only portable installs (237 tests, 3 subtests). Existing backups and
  projects are not relocated or rewritten.
- [x] Update README feature terminology for Alpha Fixer and Texture Atlas
  Builder and document the relocated controls; focused branding/documentation
  tests passed (3).
- [x] Update the Linux dependency installer's visible banner to FORMATOMANCER
  3.0. Shell syntax and the banner were checked without installing packages.
- [x] Update visible Alpha Fixer naming in theme banners/tab labels, History,
  Settings, tutorial, tooltip variants, and Alpha Painter cross-tool guidance.
  Focused branding/UI checks passed (20 tests, 1,038 deselected); persisted
  history/settings identifiers remain unchanged.
- [x] Update and verify the MainWindow Alpha Fixer tab label, tooltip,
  shortcut description, and drag-target choices/routing. Focused
  cross-surface tests passed (3).
- [ ] Audit remaining branding surfaces and both Windows packages; broad
  visual, migration, metadata, and distribution coverage remains open.
- **Compatibility audit:** the old application identifier remains in
  established settings/history, recovery, and Qt app-data paths; sibling
  portable preferences are reused when writable or copied without removing
  the source. Supported project formats/readers and existing backups are
  unchanged. Regression coverage passed for legacy settings/history,
  per-user paths, portable preferences, recovery/project behavior, and
  packaging contracts (237 tests, 3 subtests). Both actual Windows package
  variants and physical multi-monitor/DPI behavior remain unverified.
- **Acceptance:** migration tests prove legacy data remains available and
  unchanged; both packaged Windows executable variants show correct branding
  and retain access to migrated data.

### 8. Final release validation (hard release gate)

- [ ] Test all six tools, every built-in/unlockable theme, every effect
  category, and all tooltip modes.
- [x] Verify bundled FFmpeg/ffprobe in both macOS package modes on a hosted
  runner at `9eabdc4` (fresh-machine run `52077179821`, attempt 2).
- [ ] Pass packaged GUI acceptance on the supported packaged platforms; local
  widget tests are not a substitute for this release gate.
- [ ] Verify effect precedence/immediate disable, theme switching, settings
  migration, cleanup, compact layouts, native Windows interactions, multiple
  DPI scales, and extended sessions.
- [ ] Validate Atlas reconstruction, warping, seams, alpha, wrapping, projects,
  recovery, batch operation, and operation without optional 3D dependencies.
- [ ] Complete full regression tests, CodeQL, and secret scanning.
- [x] CodeQL at `8b776af` reported zero Actions/Python alerts.
- [ ] The scan after the `7d877e3` Builder change timed out and instructed not
  to retry. An agent later reported a zero-alert scan after `b9d361d`, but its
  output did not identify the scanned commit or inclusion of uncommitted
  changes; the scan after `ee1ba58` also timed out with explicit instruction
  not to rerun. Later code at `ef6740e` has no successful CodeQL result.
  Earlier failed, timed-out, and budget-exhausted attempts remain incomplete.
- [ ] Build and verify both packaged Windows variants, including
  `FORMATOMANCER.exe`, current DPI matrix, metadata, and distribution archives.
- [ ] Resolve packaged acceptance regressions from runs `52010545875` and
  `52010545857`. The Windows GUI report narrowed horizontal overflow to
  Converter in the dark compact case, but the failing inner scroll area still
  needs a diagnostic rerun. Windows stress testing also found an animated
  history GIF handle surviving temporary-directory cleanup; deferred Qt
  deletion is now drained in the stress check, and empty-queue dialogs are
  counted by successful visibility/status API rather than nonempty summary
  text. The DDS manifest now matches the decoder's unsupported-bitcount error.
  The macOS bundled FFmpeg/ffprobe checks both failed with dyld missing-symbol
  errors; frozen child-process library-path restoration now covers direct and
  imageio FFmpeg launches. Focused Linux regressions pass, but neither
  platform fix is acceptance-complete until fresh packaged runs pass.
  Follow-up runs `52014988094` and `52014988078` on `e349139` are
  `action_required` with no jobs; owner approval is required before they can
  validate the pushed changes.
- [ ] Update user/developer documentation and this roadmap with actual results;
  list remaining limitations explicitly.
- [ ] Release only after every required gate above is complete and verified.

## Change tracking

For each implementation stage, record its commit(s), focused/full test
commands and results, Windows run/link where applicable, CodeQL and secret-scan
results, and any remaining limitations here. Keep incomplete items unchecked.
Do not treat a prior result as evidence for later code changes unless the
relevant code and validation scope are unchanged.

- Commits `66d10bb`, `479023e`, and `7262587`: focused packaging and
  single-instance verification used `pytest -q tests/test_bundle_dependencies.py
  tests/test_packaged_validation_profiles.py tests/test_single_instance_branding.py
  tests/test_windows_version_info.py` (31 passed); version-resource tests were
  rerun after the platform-mocking adjustment (2 passed). The effect and UI
  results are recorded in their stages above. Secret scans found no secrets.
  Windows package validation and current CodeQL remain outstanding.
- Additional partial baseline: `pytest -q tests/test_alpha_layout.py
  tests/test_converter_layout.py tests/test_video_tool_layout.py` (114 passed,
  before later UI edits); `pytest -q tests/test_media_resource_recovery.py
  tests/test_worker_cancellation_regressions.py
  tests/test_malformed_image_resources.py` (48 passed, 7 subtests);
  `pytest -q tests/test_atomic_output_noreplace.py tests/test_svgz_input.py`
  (70 passed); and `pytest -q tests/test_tim_handler.py tests/test_xnb_handler.py`
  (45 passed). All ran with offscreen Qt.
- Commits `cf684a2` and `c00c9b9`: GIF streaming and bounded Atlas islands;
  results for those and the subsequent shutdown fix are in stages 1 and 2. Atlas tests
  used `pytest -q tests/test_texture_atlas_core.py tests/test_texture_atlas_ui.py`;
  Video used `pytest -q tests/test_video_export_responsiveness.py
  tests/test_video_precise_frames.py tests/test_video_workspace.py`.
- Settings follow-up: `pytest -q tests/test_settings_acceptance.py` passed
  44 tests and `pytest -q tests/test_theme_settings_regressions.py -k
  'layout or footer or guidance or custom_background'` passed 140 tests after
  the search fix. All of these tests used offscreen Qt. These results do not
  replace full-suite or Windows validation.
- Commits `e182936`, `76a67e3`, and `8f4e12c`: reusable atlas material presets,
  draggable polygon/freehand contour vertices, three-mode Converter metadata
  tooltip coverage, flat opaque-island detection, and adjustable opaque-border
  color tolerance. Atlas core detection tests passed (39); the focused Builder
  detection/persistence selection passed (9, 16 deselected). The isolated native
  abort case passed. CodeQL at `8f4e12c` found zero Actions/Python alerts, and
  the changed source/test/roadmap files passed secret scanning. Whole-suite,
  Windows/package, and release validation remain open. No release was
  published.
- Commit `8b776af`: key-capture dialog sizing and converter decoder mocks.
  `tests/test_shortcut_dialog_ux_regressions.py` passed 19 tests;
  `tests/test_release_readiness.py -k
  wrong_dimensions_and_lost_alpha_are_rejected` passed 1 test and 2 subtests;
  `tests/test_processing_queue_readiness.py -k
  thousand_input_queue_repeated_completion_and_cleanup` passed 2 tests. The
  captured `44 >= 46` UI assertion is addressed, but the native abort itself
  remains unresolved pending an ordered/full-suite rerun. CodeQL reported zero
  alerts on this commit; Windows workflows still require approval.
- Commit `7d877e3`: Builder now selects the first persisted material preset
  when reopened. Focused Atlas core/mapping/UI/preset suites passed (87 tests),
  with 9 preset tests also passing independently. Secret scanning found no
  secrets. A fresh CodeQL scan timed out and instructed not to retry. Current
  Windows build and fresh-machine runs 51482733397 and 51482733391 both need
  owner approval and have zero jobs. Whole-suite, native Windows/package, and
  release validation remain incomplete; no release was published.
- Commit `96c753e`: simultaneous Atlas self-wrap correction now uses one source
  snapshot and bounded, symmetric corner blending; 13 previously missing
  Converter controls have all three tooltip variants. Focused Atlas tests
  passed (114); the tooltip/manager tests were run by the implementation agent
  (56 tests, 132 subtests), and review found no significant issues. Secret
  scanning found no secrets. `PYTHONFAULTHANDLER=1 pytest -q` collected 4,853
  tests but segfaulted at 35% in the GIF stylesheet-change case. The exact
  case, its module (15 passed, 1 skipped), and ordered 23-/101-test windows
  passed; the 501-test replay was stopped incomplete. CodeQL timed out on the
  preceding Builder change and instructed not to retry; this commit was not
  scanned. Current Windows runs 51483870607 and 51483870559 are
  `action_required` with zero jobs. No release was published.
- Commit `ae25d42`: added fixed-boundary 4×4 Atlas mesh material mapping and
  Settings search reveal after scrolling. The implementation agents reported
  135 focused Atlas tests and 21 focused Settings tests passing. Secret
  scanning found no secrets. Crash-reduction runs against the `f5a8b33`
  snapshot yielded one 1,780-test prefix segfault, two later exact-prefix
  passes, passes for target-alone and first-half-plus-target, and a
  second-half-plus-target timeout at 160 seconds. The failure remains
  intermittent with no known cause. At that commit, Windows workflows
  `51488690873` and `51488690956` were `action_required` with zero jobs;
  CodeQL remained unavailable for a retry. Full regression, Windows packaging,
  CodeQL, migration, and release-gate validation remain incomplete.
- Commit `5a34083`: added theme-aware painted checkbox indicators for
  checked/unchecked, disabled, hover, and focus states, plus visual, keyboard,
  and saved-preference regressions. Focused command:
  `QT_QPA_PLATFORM=offscreen python -m pytest -q tests/test_settings_checkbox_states.py
  tests/test_settings_acceptance.py -k 'checkbox or ui_scale_preview_updates_theme_colors'
  --basetemp=.diagnostic-work/checkbox-focused -p no:cacheprovider` (3 passed).
  The broader Settings command reported 646 passed and two failures: one test
  could not import the pre-existing `imageio` dependency, and an obsolete
  stylesheet-string assertion was removed and replaced with visual coverage;
  that broad run was not repeated after the assertion change. Secret scanning
  found no secrets and read-only review found no significant issues. Latest
  Windows runs `51489708896` and `51489708916` are `action_required` with zero
  jobs; full Settings acceptance, CodeQL, packaged Windows testing, and release
  validation remain incomplete.
- Commit `e19fd9b`: queued same-atlas seam links now persist through project,
  template, and recovery settings with validation of record shape, region
  indices, edge names, and reversal flags; legacy projects without links
  restore an empty queue. Queue changes schedule recovery, and links are
  cleared when regions change or undo/redo restores a checkpoint. The focused
  seam selection passed (5 tests); Atlas core/UI suites passed (73 tests).
  Secret scanning found no secrets. An agent reported a zero-alert CodeQL
  invocation after `b9d361d`, but its output did not identify the scan target;
  no later scan was run. Latest Windows runs `51490393007` and `51490392992`
  are `action_required` with zero jobs. Cross-file seam graphs, whole-suite,
  Windows/package, and release-gate validation remain incomplete.
- Commit `08a780a`: all 35 registered Alpha Adjuster controls have complete
  Normal, Beginner, and No Filter variants, and ten Atlas contextual-help
  controls resolve through the shared registry at runtime. Preview-alpha and
  opaque-RGB atlas detection wording was corrected. Focused tooltip tests
  passed (60); focused Alpha/Atlas UI and tooltip suites passed (130). Secret
  scanning found no secrets. Latest Windows runs `51490850060` and
  `51490850014` are `action_required` with zero jobs. Atlas controls without
  existing contextual help, other tools' complete inventory, current CodeQL,
  Windows/package, and full release validation remain incomplete.
- Commit `40ecbce`: clarified GIF Builder help across all three tooltip modes
  and tested all 23 currently registered controls. The focused command in the
  Tooltip stage above passed 62 tests with 22 deselected. Some controls reuse
  broad tooltip identifiers, and GIF Undo/Redo and diagnostic controls remain
  unregistered. Secret scanning found no secrets. Latest Windows runs
  `51491291993` and `51491291959` are `action_required` with zero jobs. Current
  CodeQL, complete all-tool tooltip inventory, full regression, Windows/package,
  and release-gate validation remain incomplete.
- Commit `16f9c19`: registered Video Builder timeline clearing, import
  diagnostics, preview audio, and export presets with complete Normal,
  Beginner, and No Filter variants. Focused Video/runtime checks passed (5);
  the video/GIF tooltip registry contract passed (1, 636 deselected). Secret
  scanning found no secrets. Latest Windows runs `51491836861` and
  `51491836849` are `action_required` with zero jobs. Broader tooltip inventory,
  full regression, current CodeQL, Windows/package, and release-gate validation
  remain incomplete.
- Commit `730944a`: expanded Settings tooltip registrations and recovery/reset
  wording. Focused command:
  `QT_QPA_PLATFORM=offscreen python -m pytest -q tests/test_settings_tooltips.py
  tests/test_tooltip_manager_live_style.py --basetemp=.diagnostic-work/settings-tooltip-focused`
  passed (60). The broader command reported 105 passed and 3 failed; it was
  not rerun after two assertion fixes, while
  `tests/test_settings_acceptance.py::test_custom_background_preview_animates_video_files`
  is blocked by missing `imageio`. Secret scanning found no secrets. Latest
  Windows runs `51492465848` and `51492465859` are `action_required` with zero
  jobs. Legacy tooltips, full Settings acceptance, CodeQL, Windows/package, and
  release-gate validation remain incomplete.
- Commits `089f2de` and `7932e01`: began the Alpha Painter workspace redesign,
  retaining its existing canvas/editor controls while moving them into a
  top context/action bar, left drawing palette, central canvas, right
  inspector, and persistent bottom status bar. Compact palette controls use
  short visible labels at constrained widths and large fonts while retaining
  registered tooltip variants and accessible names. `QT_QPA_PLATFORM=offscreen
  python -m pytest tests/test_painter_workflow_acceptance.py -q` passed
  (67 tests); the combined Painter workflow, registered-tooltip, zone-alpha,
  full-layout, paste-sizing, shared-zone, alpha-label, preview, and coverage
  selection passed (367 tests). Screenshots at 1280×720 and 1920×1080 were
  visually inspected and published as linked attachments in the Painter
  roadmap entry. The earlier whole-suite outcome remains incomplete: the
  `70afbe8` run stalled at 98% for over 20 minutes without a summary and was
  terminated; targeted suffix reruns have not reproduced or attributed the
  active test. No full-suite pass is established. Advanced brushes/workspaces,
  broader regression, current CodeQL, Windows/package, and release validation
  remain open.
- Commit `09827c2`: corrected Painter Save, zone-alpha, erase, edge-snap, and
  Line brush-size guidance across Normal, Beginner, and No Filter. Registry
  completeness/runtime tests passed (9); changed modules/tests compiled and
  `git diff --check` passed. Secret scanning found no secrets. A CodeQL attempt
  timed out at prior HEAD `d0b2db9` before the Painter changes were committed;
  no retry was made. Latest Windows runs `51493960912` and `51493960854` are
  `action_required` with zero jobs. Complete tooltips, full regression,
  current CodeQL, Windows/package, and release-gate validation remain incomplete.
- Commit `b4c6cc5`: added mode-aware help for Atlas file/project actions,
  selection, detection, region editing, extraction/replacement, material/mesh,
  seam, wrapping, tile, and reconstruction controls, with runtime inventory
  coverage in Normal, Beginner, No Filter, and Off. The focused Atlas selection
  passed 62 tests (17 tooltip, 30 Atlas UI, 15 material-mapping UI). Secret
  scanning found no secrets. Latest Windows runs `51493960912` and
  `51493960854` are `action_required` with zero jobs. Unregistered/dynamic
  application controls, full regression, CodeQL, Windows/package, and
  release-gate validation remain incomplete.
- Commits `c9dc178`, `023d5df`, and `836f31b`: enabled write-through Windows
  journal/output replacement and process-lifetime locking, persisted selected
  GIF frames with source-GIF fingerprints, and added Windows Converter
  recovery regressions to the build workflow. Converter validation passed
  (335 passed, 3 skipped, 2,653 subtests); the combined Video selection passed
  (498 passed, 12 skipped, 7 subtests), including 3,000-frame seeking. The
  Linux MainWindow resource plateau, GIF shutdown, and GIF style-change
  checks passed (8). Secret scanning found no secrets. CodeQL reported zero
  alerts after `023d5df`; the post-`836f31b` scan timed out and instructed not
  to retry. Windows build run `52010175515` is `action_required` with zero
  jobs and needs repository approval; Windows execution and packaged builds
  remain unverified. Whole-suite native abort/hang and external-writer
  overwrite races remain open.
- **Painter transparency and Continuous Planar Material follow-up — partial:**
  the Painter canvas now renders transparency over a checkerboard and defaults
  to showing zero-target-alpha zone overlays; the overlay remains a preview
  treatment and does not change exported alpha. The default preference is
  enabled for new settings while an explicitly saved user choice is preserved.
  Pointer-driven painting, visible painted coverage, exact saved zero/partial
  alpha, undo, and checkerboard output are covered by the real-window tests.
  Continuous Planar Material source, shared-material, mapping, and advanced
  settings now occupy labeled vertical sections; region/origin fields and
  clear-mask buttons have contextual accessible names, and the long guidance
  text wraps. At 520×620 the populated dialog scrolls vertically without
  horizontal scrolling. Linux/offscreen integrated Painter and Atlas dialog /
  workflow selection passed 225 tests; populated Painter 1280×720 and compact
  dialog screenshots were inspected. The Windows painting issue is not
  confirmed resolved, no Windows execution or DPI 1.5/2 visual acceptance was
  performed, and the broader Painter redesign, full Atlas requirements,
  whole-suite lifecycle stability, and release gates remain open.
  Secret scanning found no secrets and CodeQL reported zero Python/Actions
  alerts. Latest hosted runtime and Windows build runs (`52163058203`,
  `52163058209`) ended `action_required` with zero jobs; they are not validation
  results and no approval was requested.
- **Atlas material-apply prerequisites — partial:** the Apply action is disabled
  until an atlas, material source, and valid editable target are available. It
  responds to region locks, mapping and target-scope changes; the material workspace
  guidance identifies the missing prerequisite. UI regression coverage checks
  enable/disable transitions. The integrated Atlas UI, material-mapping, and
  editing workflow selection passed 164 tests with three existing Pillow
  deprecation warnings. This does not establish the broader material mapping,
  reconstruction, populated-layout, or Windows acceptance requirements.
- **Painter live result and queue readability — partial:** the canvas formerly
  drew the source alpha rather than the current output alpha. It now uses the
  same zone priority, output enablement, soft coverage, and optional aligned
  reference-alpha logic as Apply, then draws independent colored mask overlays.
  Accessible Result, Original, Alpha Channel, and left-original/right-result
  split views are available in the canvas toolbar; the view and highlights do
  not alter output. If rendering fails the canvas explicitly reports that it
  is showing the original instead of silently claiming it is the result.
  Real-window offscreen pointer tests verify painted alpha 0/255, preview
  modes, saved PNG values and undo; separate tests compare reference restoration,
  disabled/locked zones and overlapping soft-coverage priorities with Apply.
  The earlier default-highlight change had left 12 keyboard-overlay assertions
  expecting the old default; these were corrected without removing the checks.
  Alpha Fixer and Converter queue rows now display filenames and parent-folder
  names while retaining the complete original paths in item data/tooltips and
  processing; shared-browser labels remain unchanged.
  Linux/offscreen Painter-focused tests passed (422 before one additional
  passing soft-overlap test), queue/Painter selection passed (293),
  layout/browser/Painter tooltip selection passed (215), and Converter/Alpha
  layout and processing passed (315, 3 skipped, 2,653 subtests). The
  Painter/tooltip follow-up passed 179. Synthetic 1280×720 Painter and Alpha
  Fixer screenshots with two loaded thumbnail rows were inspected in the
  default light style at scale 1, not accepted as a theme/DPI matrix.
  A 2048×2048 synthetic live preview with one large highlighted zone took
  0.187 seconds with 257,052 KiB peak process RSS; larger images and repeated
  stroke responsiveness require optimization and representative measurement.
  Windows painting, drag/gradient preview-to-commit fidelity, the Atlas
  inspector and detection requirements, full lifecycle stability, other tools,
  high-DPI visual acceptance and release gates remain open. Latest hosted
  runtime and Windows runs (`52169797269`, `52169797300`) ended
  `action_required` with zero jobs; these are not validation results.
- **Atlas detection review and transparency refinement — partial:** checked
  bounds-only detection candidates can now be refined into editable masks from
  the current alpha threshold without changing atlas pixels or existing regions.
  The operation preserves existing candidate masks, enforces a combined
  16-million-pixel budget and the existing run limit, and commits no partial
  review changes when refinement fails. Candidate checks now control action
  availability and show a count; failed or empty rescans retain the pending
  review and its checks. Large run-mask candidates use a bounded vector overlay
  rather than losing their preview above four million pixels. Highly fragmented
  masks are rejected before allocating large run-index arrays. The default
  Atlas split now favors the canvas at compact widths while saved splitter
  proportions still restore. On Linux/offscreen, 294 focused Atlas detection,
  mask, project, undo, material, export and tooltip tests passed, including
  a 4096×4096 synthetic run-mask preview and a refined mask carried through
  PNG export and project reload. Synthetic populated review screenshots were
  inspected at 1280×720 and 640×480, scale 1, default light style; the compact
  inspector still requires scrolling and tabs remain crowded. This is not
  semantic detection, opaque-material segmentation, 8192² acceptance, native
  Windows validation, or the complete workspace redesign.
- **Painter stroke compositing — partial:** brush, eraser and restore strokes
  update bounded full-width strips of the live preview, with full rebuilds for
  global changes, labels and coverage-presence transitions. Bounded coverage
  counts avoid repeatedly scanning full masks during restore strokes. The
  implementation agent reports 453 Linux/offscreen tests passed, with one
  initial window failure passing on retry. Its synthetic 2048², one-zone
  benchmark measured median incremental composition at 1.14 ms versus 78.16 ms
  for a full rebuild; separate presence-check measurements are not end-to-end
  interaction timings. Reference preparation, undo snapshots and full rebuilds
  can still process the entire image. Native Windows painting, large-image
  interactive acceptance and the wider Painter roadmap remain unverified.
- **Atlas review and Painter coverage follow-up — partial:** the prior Atlas
  detection-review and Painter incremental-compositing work is committed and
  was confirmed on the remote at `67d3862`; independent reviews found no
  significant defects in that commit. Checked detection candidates can now be
  merged as one pending editable mask without changing the atlas or existing
  regions. Unchecked candidates remain pending; holes and disconnected areas
  remain excluded. Bounds-only candidates contribute their entire rectangle,
  and existing atlas-pixel and mask-run limits apply. The implementing agent
  reports 161 Atlas core/UI/tooltip tests passed, including opaque detection,
  merge, preview, material application, undo/redo and exported PNG pixels;
  six additional tooltip-mode tests passed after registration.
  This is manual review, not automatic material segmentation or HD acceptance.
- Painter polygon completion previously flattened existing fractional brush
  coverage across the zone, and could write to a newly selected or newly locked
  zone. It now preserves prior coverage and cancels pending polygons on zone
  switches or locking. Gradient accumulation now respects the legacy mask
  value 1 as full coverage and represents newly generated fractional value 1
  by the minimum supported soft value 2. Restore Alpha also displays the brush
  cursor. Linux/offscreen Painter coverage, incremental compositing, workflow
  and label tests passed (146); 14 selected real-window cases passed, including
  pointer edits, PNG alpha, polygon undo/redo and cursor rendering. A broader
  Painter run reported 159 passed and two failures: in the compact offscreen
  workspace the history overlay intercepted the zoomed rectangle test's
  starting point. The case subsequently passed in one theme and failed in
  the other on isolated rerun; this input-interception issue remains open and
  its assertions were not weakened. An actual pointer-painted synthetic
  screenshot at 796×796, Panda Dark, scale 1 was inspected; the canvas and
  inspector still require layout refinement.
  Secret scanning found no secrets. The required post-commit CodeQL run timed
  out without an alert result and explicitly instructed not to retry. Native
  Windows painting, full-suite stability, high-DPI visual acceptance, 4096² /
  8192² selection, and the remaining cross-tool and Atlas roadmap are open.
- **Painter gesture interruption — partial:** switching zones or tools, or
  locking the active zone during a gesture, now ends that gesture before it
  can continue on a different or locked zone. Already-painted strokes remain
  undoable; unfinished shape and gradient previews are discarded. On
  Linux/offscreen, 38 selected real-window cases passed, including interruption
  and undo across freehand, shape, gradient, transform and restore gestures
  in both effects configurations. The 146 focused coverage, compositing,
  workflow and label tests also passed. This does not resolve the compact
  history-overlay interception or establish native Windows acceptance.
  A 640×480 populated Atlas candidate review was checked by geometry and text
  measurements, not visually: controls required scrolling and longer button
  labels risk clipping. Compact visual acceptance remains open.
- **Painter hit testing and Atlas navigation — partial:** the previously
  reproduced compact-window failure was an actual Undo/Redo overlay button,
  not merely its blank frame, covering the image. History, visibility and zoom
  controls now occupy a horizontally scrollable action bar outside the canvas.
  Keyboard focus reveals controls within that bar. Main-window click effects,
  cursor trails and background overlays were inspected and remain mouse
  transparent; the separately interactive toast retains its close button.
  Linux/offscreen real-window tests exercised the formerly intercepted rectangle
  coordinates with effects on and off, saved alpha 0 and untouched alpha 211,
  and clicked Undo/Redo through the real hit target. A pointer-painted Panda
  Dark screenshot at 792×626, scale 1, was inspected. Painter interaction,
  workflow, tooltip and preview-queue tests passed (325). This does not establish
  native Windows behavior, full overlay inventory or high-DPI acceptance.
- The Atlas region inspector now starts with the existing region list, name and
  lock-state filters, selection details and contextual actions; an explicit
  workspace-context selector makes existing inspector tabs discoverable. Filters
  keep underlying region indices and report a hidden selection instead of
  changing it. The implementation agent reported 179 Atlas UI/tooltip tests and
  five selected end-to-end workflows passed, with an earlier material-preview
  failure passing on rerun. No populated Atlas screenshot was inspected in this
  increment. General opaque segmentation, contour refinement, HD processing,
  workspace redesign, shading/depth, materials, other tools and the complete
  release acceptance remain open. An independent review reported no significant
  findings. The post-commit CodeQL request timed out; the current increment has
  not received a completed CodeQL scan.

#### 2026-12-28 Shared UI milestone follow-up (partial)

- Reviewed the failing core assertions and Atlas tooltip inventory against the
  current implementations. Updated stale source/fixture expectations to test
  current behavior instead of adding compatibility code, and repaired the
  No Filter tooltip inventory so each control has six distinct alternatives.
  The core suite passed (644 tests and 30 subtests); tooltip/theme-effect tests
  passed (31), and the Atlas UI/splitter selection passed (77) before the latest
  selector-label refinement. The two focused filter/selector tests passed after
  that refinement.
- Shared semantic primary actions now use the active theme accent and provide
  hover, pressed, disabled, and keyboard-focus states. The Atlas region-filter
  clear action is named, clears the filter through a real button interaction,
  and is disabled when there is nothing to clear. Atlas inspector context
  labels are shortened for narrow layouts; full names remain available as
  option tooltips and the selected context's accessible description.
- Inspected populated Atlas and Painter captures and six-tool workspace
  captures. The cross-tool scale-1 layout/screenshot selection passed 220 tests.
  Atlas screenshot sizing and compact Alpha/Converter geometry tests passed
  serially at scale factors 1.5 and 2; GIF/Video desktop acceptance passed at
  both scales. DPI-aware Atlas screenshot tests passed at 1.5× and 2×, and the
  populated 2× Atlas capture was visually inspected.
  These are Linux/offscreen checks, not native Windows or physical-monitor
  validation.
- The scale-2 offscreen virtual desktop is only 800×800 physical pixels
  (approximately 400×400 logical pixels), too small to meaningfully accept
  larger compact-window cases such as Video's 480×400 logical layout. A broad
  parallel DPI run also collided on shared test build directories; its failures
  are not accepted as product results. Only the serial, scoped high-DPI runs
  above are reported as passing.
- The latest observed Windows build and fresh-machine runtime workflows for
  commit `b7276af` ended `action_required` with zero jobs, so they provide no
  hosted build/runtime validation. The latest local theme/effect suite passed,
  but the native Qt theme-switch crash and Windows painting behavior remain
  unverified.
- This increment improves shared action styling and Atlas discoverability; it
  does not complete the requested six-tool redesign or visual acceptance. The
  clipped/scrolling Atlas inspector, status-message persistence, populated
  asset-browser workflows, dialogs, and the broader layouts still need work.
  Selective Alpha, Converter, GIF/Video, Settings, Atlas detection and editing,
  advanced surface/material/LOD requirements, lifecycle behavior, and the
  remaining roadmap requirements remain open. No requirement in these areas is
  marked complete based solely on widget presence or focused tests.

#### Dedicated Atlas Builder workspace redesign — partial

- [ ] Keep acceptance states separate: structural completion requires coherent
  selection-specific inspector sections and a functional project browser;
  functional acceptance requires the full populated editing, history and
  persistence workflows; visual acceptance requires representative rendered
  results and layouts across supported sizes, themes and scales; native Windows
  and physical mixed-DPI verification remain separate release evidence.
  Do not start the next tool redesign on the basis of partial Atlas controls.
- [x] Add project-browser name/group filtering with expanded matching sections
  and restoration of the previous expansion state. Context menus reuse the
  editor's undoable region lock/duplicate/remove and detail/shading visibility,
  order and removal actions; locked regions cannot be removed. Detail mirror
  copy is also available. This is a partial management surface, not acceptance
  of browser management for all item types.
- [x] Fix the deferred splitter-layout teardown failure. A closed secondary
  Atlas builder could retain pending callbacks beyond the lifetime of shared
  QSettings. Splitter-owned layout helpers now cancel restoration when their
  settings backend is destroyed; Atlas cancels pending restores on close and
  resumes them if reopened. Its deferred initial sizing also uses the guarded
  settings lifetime. Saved proportions are scaled to the current splitter
  extent before restoration. Regressions cover destroyed settings, pending
  callbacks, close/reopen and restored proportions.
- [x] Run the complete Atlas end-to-end suite after the lifecycle fix without
  weakening its assertions. On Linux/offscreen the shared layout, Atlas UI and
  end-to-end suites passed **138 tests** (three Pillow deprecation warnings);
  Alpha, Converter and GIF layout suites passed **115 tests**. This does not
  establish native Windows, physical mixed-DPI, visual or complete workflow
  acceptance.
- [ ] Close the structural milestone only when browser management covers
  appropriate import/add, selection, organization, rename, preview, duplicate,
  removal, visibility and protection for each supported item type; selection,
  filters, undo, persistence and linked-atlas identity stay synchronized.
- [ ] Close the inspector milestone only when each selection and active
  operation exposes its basic properties and primary actions without excessive
  navigation, advanced settings remain accessible, and existing capabilities
  are retained and verified at compact and desktop sizes.
- [ ] Close workflow acceptance only after representative atlas and material
  files pass opening, import, editing, preview/cancel/apply, undo/redo,
  save/reopen and export, with native-dialog alternatives and populated
  layouts checked across available themes, font sizes and DPI scales.
  Include replacing a region, Details, shading/depth, and linked-atlas
  management, checking rendered results as well as persisted state.
  Native Windows and physical mixed-DPI validation remain separate release
  evidence; packaged validation remains deferred to milestone gates.
- [x] Establish a compact primary action row for Open, Import, Save, Undo,
  Redo, and Export; keep secondary selection/project actions grouped below it.
  Theme-aware button borders and colors remain in effect while Atlas action
  padding is compacted so inherited theme styles and larger fonts do not force
  the requested compact window to grow.
- [x] Add a project-browser / canvas-and-inspector splitter structure. The
  navigational browser projects the current atlas/workspace, editable regions,
  Details and shading layers, material, reference alpha, and imported assets.
  Selecting entries routes to the existing editor controls rather than creating
  duplicate editing state; empty material/reference entries route to existing
  import actions.
- [x] Keep the central Atlas canvas persistent beside the existing contextual
  inspector, with independent resizable splitter proportions and saved layout.
  The browser collapses by default below 900 logical pixels and can be reopened
  through a named Files control. The compact default and toggle state are
  covered by UI tests.
- [x] Exercise the loaded-atlas workflow with a real canvas pointer selection,
  a TGA replacement import, material preview/cancel/apply, undo/redo, and PNG
  export readback. The exported RGBA pixel, including preserved alpha, is
  checked. The focused Atlas/browser/material/workflow/tooltip/workspace
  selection passed **273 tests** on Linux/offscreen (three existing Pillow
  deprecation warnings).
- [x] Inspect populated synthetic 384×256 Atlas captures: dark desktop at
  1280×800 / scale 1 and 2; light mid-size at 900×660 / scale 1.5; and light
  compact at 640×520 / scales 1 and 2. The project browser and primary actions
  remain visible at desktop sizes; compact captures keep a prominent canvas,
  readable primary actions, and accessible browser toggle. The 900×660
  inspector still scrolls vertically. These are synthetic Linux/offscreen
  layout captures, not rendered-quality acceptance on representative game
  textures, native Windows execution, or physical mixed-DPI hardware.
- [x] Add a fixed, selection-aware contextual action card above the existing
  editing pages. It exposes selected-region naming, duplicate/remove and
  expandable region properties; material import/preview/cancel/apply; and
  detail/shading layer actions, including editable detail names. These actions
  route through the existing editor controls and undoable operations rather
  than duplicating state. Focused regressions cover region context, detail
  rename/browser synchronization, and material preview/cancel/apply. This was
  an intermediate design: its controls have subsequently been moved into their
  corresponding editor pages.
- [ ] Complete contextual inspector redesign. The separate fixed card has
  been removed: region, material, detail, shading and asset actions now live in
  their respective editing sections, with expandable detail, depth and
  material settings. The implementing agent reported 235 passing Atlas UI,
  Details, Shading, material-mapping and end-to-end tests on Linux/offscreen
  (three Pillow deprecation warnings). The existing workspace selector and
  other detailed pages remain;
  operation-specific properties/actions for every supported selection,
  excessive navigation and scrolling across populated workflows, and
  retention of every capability still need complete acceptance.
- [ ] Complete the unified browser as a project-management surface rather than
  a navigational projection; verify real imported asset/library navigation,
  selection synchronization, native-dialog fallback, error/empty states, and
  practical large-project browsing. Asset nodes now expose rename, category
  organization, duplicate, favorite, export and removal actions; failed
  linked-workspace reads now appear in the tree and status. Browser coverage
  for all layer/reference/material/atlas types, practical large projects and
  linked-member operations remains open.
- [x] Add direct material/fabric asset-to-region dragging from the offline
  library. Preview stages image/settings without pushing history or persisting
  recovery state; hit testing honors region bounds, polygon/contour holes and
  run masks, and any overlapping locked region refuses the drop. Apply creates
  one image/settings history checkpoint so undo/redo restore the corresponding
  material settings and scope; cancel/failure restores the prior material,
  settings, sampling handles, selection and inspector without consuming redo.
  External file drops remain available. Focused drag/cancel/locked-target/
  apply/undo/redo and preset-failure rollback tests passed in the full
  301-test Atlas UI, material, Details, shading, workflow, asset-library and
  workspace run on Linux/offscreen (three existing Pillow deprecation
  warnings). This is targeted functional evidence, not complete Atlas
  workflow acceptance.
- [ ] Verify opening an atlas through the primary toolbar and complete
  import/select/edit/preview/cancel/apply/undo/save/export flows using
  representative real assets and native file dialogs. Current automated pixel
  coverage uses a generated fixture and patches the native file-dialog result.
- [ ] Inspect actual populated Atlas editing screenshots at compact and desktop
  dimensions across available themes, font extremes, and DPI 1/1.5/2, including
  resizable panel behavior and each contextual workflow. Current captures do
  not establish the full visual acceptance matrix or correct material/art
  quality. Fresh synthetic Linux/offscreen desktop and compact captures were
  inspected while previewing a material on a populated atlas; compact mode
  with the browser open gives the canvas very little width, and the inspector
  still requires vertical scrolling. These captures are limited evidence, not
  representative game-texture results, the full theme/font/DPI matrix, native
  Windows execution or physical mixed-DPI testing. The compact browser can be
  collapsed to recover canvas space.
- [ ] Continue the dedicated milestone without closing existing acceptance:
  dialog geometry and contextual actions; opaque/material detection and
  full-resolution memory bounds; editable contours and candidate review;
  mapping, retouching, masks and deformation; character/surface reconstruction;
  clothing/fabric, shading/depth and environmental editing; seams, wrapping,
  cross-atlas LOD, recovery, and optional 3D remain governed by Stage 2 and the
  final release gates above.
