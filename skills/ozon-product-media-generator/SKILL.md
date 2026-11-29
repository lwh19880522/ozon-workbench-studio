---
name: ozon-product-media-generator
description: Use when Ozon V2 image task packages must run single-threaded as one-product media closures: frozen white-background identity anchor, one 4x2 grid, immediate 3:4 crop and validation, failed-slot-only repair, per-product video and cover completion, then one batch-wide upload phase after every product is media-ready.
---

# Ozon Product Media Generator

## Core contract

This is the only Ozon workbench image-generation skill. Run the complete flow
single-threaded in the current task as a local-first one-product closure: generate and
checkpoint one raw 4x2 grid, immediately crop and validate its eight panels,
repair only failed slots, then build and validate that product's video and
cover before starting the next product. Never create parallel or delegated
generation tasks. Claim one package at a time (optionally scoped with
`--run-id <run_id>`). Never generate grids for several products first,
and never upload any product until all products in the target or oldest
batch have completed their local image, video and cover media. When running
local-only generation or repair, stop after local staging (`stage-media`) and
perform no external upload.

Read generation packages from `image_tasks/pending`; staged raw grids live in
`image_tasks/grid_ready`; claimed packages live in `image_tasks/in_progress`.
Use `scripts/ozon_image_task_inbox.py` for claiming (`claim-next` / `claim-next --run-id <run_id>`),
raw-grid staging, local slideshow assembly (`build-slideshow`), local media staging
(`stage-media`), and—only in the explicit upload phase—automatic public media
and direct Ozon upload. A normal package command is `RUN package_id=<id>` and
its `assignment.phase` is authoritative.

For a new product, make exactly two image-generation calls (two true model calls;
never substitute synthetic local placeholders or PIL-only mockups):

1. Use all locked subject evidence images to generate one reusable clean white-background subject.
   Preserve the exact set quantity and set composition, then verify and freeze
   it as the identity anchor.
2. Use that frozen anchor as the only image input to generate one 4x2 grid
   containing all eight finished gallery panels.

The white anchor is persistent and immutable. After verification, every
finished-grid and selected scene-repair call must use the exact one-item array
`referenced_image_paths=[<same verified white anchor path>]`. The frozen file
is Reference Image 1, the only product-identity source and the only image input.
Do not attach Reference Image 2, Ozon images, supplier evidence images,
unselected variants, prior scenes, or conversation images. Do not use
`num_last_images_to_include`.

## Sequential batch flow

1. Local-first batch gating: complete all local generation, validation, selected
   repairs, slideshow assembly, and `stage-media` steps without starting any
   external upload channel. In local-only mode, skip `media-start` and
   `upload-gallery` completely (no external upload). Only when explicitly
   entering the upload phase after the batch is locally media-ready, run
   `scripts/ozon_image_task_inbox.py --runtime-root <runtime> media-start`.
   It must automatically start a local read-only media server and a free anonymous Cloudflare Quick Tunnel.
   User-supplied buckets, domains, public URLs, accounts, tokens and upload
   channels are not part of this workflow. If automatic startup fails during an
   upload phase, claim nothing; report the local gateway error.
2. Read status and run `claim-next` (pass `--run-id <run_id>` to scope to an
   explicit batch). Process only the returned package and obey
   `assignment.phase`. One active package at a time remains a hard single-thread
   rule. The inbox enforces immediate per-product crop completion and the final
   batch-wide upload barrier.
3. Require `schema_version=3`, `status=in_progress`, `slot_count=8`,
   `aspect_ratio=3:4`, `generation_mode=single_thread_8_grid`,
   `grid_layout=4x2`, `public_media=auto_quick_tunnel`,
   `direct_ozon_upload=true`, `return_to_workbench=false`, and required video
   and cover fields. Require a positive `seller_import_task_id`. The store
   target must be either `binding_state=bound` with a positive `product_id`, or
   `binding_state=awaiting_ozon_product` with no product ID yet. An unbound
   package is still a valid generation task, but it cannot publish until the
   workbench later binds the exact Ozon product.
4. Require the identity contract to declare `required=true`,
   `source=generated_white_anchor`, `reference_index=1`, `reference_count=1`,
   `additional_image_references_allowed=false`,
   `reuse_for_all_finished_calls=true`, `reuse_for_repairs=true`,
   `product_identity_source=white_anchor_only`, and
   `composition_source=fixed_skill_prompt_only`.
5. Verify the locked `subject_master`, selected SKU receipt, selection hash,
   exact sales unit, quantity, set composition, every local evidence file and
   every SHA-256. Do not fetch or materialize Ozon gallery images.
6. Read [prompt-contract.md](references/prompt-contract.md). Load
   [white-subject-prompt.txt](assets/white-subject-prompt.txt),
   [ozon-commercial-infographic-core-prompt.txt](assets/ozon-commercial-infographic-core-prompt.txt),
   [gallery-8-grid-prompt.txt](assets/gallery-8-grid-prompt.txt), and
   [repair-slot-prompt.txt](assets/repair-slot-prompt.txt) byte-for-byte.
   Prepend the shared core to the gallery and scene-repair wrapper, never to
   the white-anchor call.
7. Generate the white anchor from all locked selected-SKU evidence. Preserve
   exact identity, quantity and composition. Reject changed silhouette,
   proportions, geometry, color, material appearance, structure, parts,
   accessories, print, markings or package contents. Freeze its absolute path
   and SHA-256 for the whole package. Reuse every hash-verified checkpoint.
8. Build one prompt-only blueprint for each of `main_01`, `main_02`,
   `detail_01` through `detail_06`. Keep the existing storyboard, evidence-safe
   Russian copy and visual-diversity rules from the prompt contract.
9. Raw-grid generation: when `assignment.phase=grid_generation`,
   heartbeat, generate or reuse the frozen white anchor, then make one blocking
   gallery call for that product at a 3:2 whole-canvas ratio using only
   `referenced_image_paths=[<frozen anchor>]`. Save the untouched raw grid and
   run `scripts/ozon_image_task_inbox.py --runtime-root <runtime> stage-grid
   --package <id> --grid <absolute-grid-path> --white-anchor <absolute-anchor-path>`.
   This records both absolute paths and SHA-256 values and moves the package to
   `image_tasks/grid_ready`. Immediately run `claim-next` again; it must return
   the same package with `assignment.phase=grid_crop`. Do not generate another
   product's grid first.
10. Product crop and validation: re-verify the package ID, run ID, seed ID,
    frozen-anchor path and hash, and
    raw-grid path and hash before running
    `scripts/ozon_image_worker.py crop-grid --layout 4x2`. Map row-major crops
    to the eight fixed slots. Cropping must not stretch a panel; each output
    remains exact 3:4. Finish staged grids one at a time without starting a newer batch.
11. Inspect every crop against the locked 1688 truth and the frozen anchor.
    Reject any panel whose subject identity, silhouette, proportions,
    geometry, quantity, parts, structure, color, material appearance, selected
    variant, accessories, or markings changed. A visually attractive but
    changed product is invalid. Never change the anchor to make a panel pass.
12. Validate each panel's role, distinct composition, safe area, readable
    Russian copy and evidence-backed claims. Every accepted receipt records
    `ozon-image-v9`, the frozen anchor path and hash,
    `identity_anchor_reference_index=1`, `identity_anchor_attached=true`,
    `identity_anchor_reused=true`, `image_reference_count=1`,
    `additional_image_references_attached=false`,
    `locked_subject_preserved=true`, and
    `product_identity_source=white_anchor_only`.
13. A copy-only defect uses deterministic local typography. For scene or
    product-truth defects, collect the exact failed slot IDs and regenerate
    those slots one at a time with the same sole frozen white anchor. If three
    slots fail, make exactly three single-slot repairs; never regenerate the
    grid or an accepted slot. Revalidate each replacement immediately and
    continue until all eight slots are accepted or that slot reaches its limit
    of two scene repairs.
14. Only after all eight slots are accepted (with verified `ozon-image-v9`
    receipts and execution receipts), inspect all accepted files with
    `view_image`, then build or reassemble and validate `slideshow.mp4` and
    `video_cover.jpg` via `build-slideshow` for this product. Run `stage-media`
    with the eight ordered accepted images, video and cover. This records the
    complete local media and receipts and returns the package to `pending` with
    `resume_mode=upload_only`; it does not upload anything.
15. Run `claim-next` (with `--run-id <run_id>` when scoped). While another normal
    product or selected repair exists in the same batch, the inbox must return
    its local work before any `upload_only` package. Repeat steps 7-14 one
    product at a time. Do not start a newer batch. If the run is local-only,
    stop here once every product in the batch is staged locally; do not perform
    any external upload.
16. Only when external upload is explicitly authorized and all products in the
    target/oldest batch have passed image validation and staged their own video
    and cover may `claim-next` run `assignment.phase=upload_only`. Start the
    gateway with `media-start` if not already running, then upload the
    media-ready products one at a time with `upload-gallery`. A bound package
    publishes through the automatic gateway, replaces the exact Ozon gallery
    and submits video fields. An unbound package moves to
    `image_tasks/awaiting_product` with its generated media intact; after exact
    binding it returns as `upload_only` and must reuse those files without
    regeneration or recropping. End the upload phase only when `pending` = 0,
    `grid_ready` = 0 and `in_progress` = 0, then run `media-stop`.

## Repair and stop gates

For `repair_pending`, read `repair_request.slot_ids`,
`repair_request.frozen_sha256`, and each `review_issue_code` and `review_note`.
Process only the explicitly selected slots in `repair_request.slot_ids`.
Never reopen or regenerate an unselected `accepted` slot, and verify every
unselected slot's file hash still matches `frozen_sha256`. Run a true
single-slot model call per selected scene/truth slot using the same sole frozen
white anchor, record updated receipts, inspect all eight final images with
`view_image`, reassemble `slideshow.mp4` and `video_cover.jpg` via
`build-slideshow`, and run `stage-media` locally (no external upload on
local-only repair runs).

A missing SKU or subject gate blocks only that product. Fail or release it with
the exact reason, then continue sequentially with the next eligible package.
Never auto-resume a stopped product. A gateway-wide, inbox-wide or evidence
store failure may stop the batch; a single product failure may not.

## Boundaries

- Locked selected 1688 SKU evidence is product truth; the white anchor is a
  derived immutable identity image and cannot introduce new facts.
- Upload only the eight validated images, slideshow and cover to the resolved
  product. This directly replaces the product gallery in Ozon.
- The skill never returns generated files to the workbench and never edits
  price, inventory, business attributes, source code or final approval.
- Never bypass SKU, subject, identity, truth, image-quality or review gates.
