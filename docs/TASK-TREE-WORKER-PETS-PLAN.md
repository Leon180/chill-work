# Task tree + worker pets: design and feasibility

Date: 2026-10-21

## Product direction

Make the main panel the task-family view and keep a compact desktop fleet visible at the top of the screen as an OS-level overlay. It should remain above ordinary windows as the user switches apps, and aim to remain visible across Spaces and full-screen apps, subject to macOS behavior verified on-device. A task tree answers **what work belongs together**; one stable pet identity per worker answers **who is doing it and how that worker is doing**. These are separate relationships: task parent/child links must not be inferred from agent delegation, and a worker may be linked to more than one task.

The strip should show every currently tracked worker, not only workers who need attention. Each pet's pose and motion should communicate task state at a glance, reinforced by a short text label. A comic speech or thought bubble periodically presents that worker's latest meaningful progress. Selecting a pet opens that worker in the panel. Selecting a task in the panel shows its worker(s), task state, and existing PR/CI/deployment progress.

## Feasibility

**Feasible with the existing architecture.** A Swift menu-bar app already hosts a transparent floating `NSPanel` and a WebKit page. It already reports hit regions to preserve click-through, supports pet selection/dragging, and opens local panel URLs. The panel already exposes worker rows and state groups through `/api/state`; task progress is exposed separately, and `panel/tracking_tree.py` already normalizes ClickUp subtasks.

The work is integration, not a new desktop runtime. The main gaps are:

- Desktop page currently reads `/api/open-items`, which intentionally filters for attention; it cannot represent the full worker fleet.
- Desktop rendering uses one shared actor from `pets.json`; the main panel already has per-session actor assignment and overrides in local storage, but that identity is not shared with the desktop page.
- Progress rows currently flatten ClickUp tasks, so the task-tree UI needs parent/child links and a source-aware way to connect worker sessions to tasks.
- The overlay currently uses the primary display only. The existing floating-panel setup is a strong starting point for cross-app visibility; its Spaces and full-screen behavior needs testing against the stronger requirement of remaining above apps during app switching and full-screen use. Keep explicit hide/pause controls. macOS system surfaces and OS-managed transitions may still take precedence.

Apple documents `NSPanel` as an auxiliary/floating window, `canJoinAllSpaces` as appearing in all Spaces, and `fullScreenAuxiliary` as displaying on the same Space as a full-screen window. These properties make the desired behavior plausible, but do not promise that an app can cover every system surface or every full-screen configuration. See [NSPanel](https://developer.apple.com/documentation/appkit/nspanel), [canJoinAllSpaces](https://developer.apple.com/documentation/appkit/nswindow/collectionbehavior-swift.struct/canjoinallspaces), and [fullScreenAuxiliary](https://developer.apple.com/documentation/appkit/nswindow/collectionbehavior-swift.struct/fullscreenauxiliary).

## Proposed experience

### Main panel

- Default to a task-family tree: parent task, subtasks, status, assignee/worker pet, and compact PR/CI/deployment signals.
- Keep a fleet summary for workers without a linked task, so the tree never hides an active agent.
- Selecting a worker filters/highlights its task links and opens the existing session detail. Selecting an unlinked task remains useful as a task row.
- Preserve current spatial/focus view as an alternate view during rollout.

### Desktop strip

- One persistent pet per worker session, including working, waiting, permission-blocked, delivered, stopped, and unknown states. Closed sessions are excluded by default; optionally expose them behind a “show completed” control rather than filling the strip with historical workers.
- Give each state a legible pose/motion language: active work, thinking/waiting, blocked/asking, delivered/celebrating, stopped/resting, and unknown/uncertain. Status remains readable without animation or color and respects reduced-motion preference.
- Periodically show a comic speech or thought bubble with the latest meaningful progress for that worker. Use short, source-backed snippets; stagger workers so bubbles do not all appear at once; keep each bubble visible long enough to read, then let it fade. Avoid repeatedly announcing unchanged progress; expose a quiet mode and cadence control.
- Clicking a pet opens that worker's detail. A bubble can be clicked to open the cited task/event. Dragging repositions the fleet; provide a menu-bar toggle plus hide/pause and quiet controls.
- At high counts, keep all workers represented in a horizontally scrollable or collapsible top strip rather than silently truncating. The overlay may have a configurable height and density.

## Detailed UI/UX plan

### 1. Establish the worker state language

Use a small, consistent set of visible states so users can learn the pets without reading a legend every time:

| Worker state | Pose / motion | Bubble tone | Always-visible cue |
|---|---|---|---|
| Working | focused / typing; calm loop | speech: latest concrete milestone | `Working` + task label when linked |
| Waiting for reply | looking up / thinking | thought: what input is needed | `Needs reply` |
| Permission blocked | raised paw / alert | speech: permission needed | distinct permission marker + `Blocked` |
| Delivered | presenting / small celebration | speech: what was delivered | `Ready to review` |
| Stopped | resting | no repeated bubble unless state changes | `Stopped` |
| Unknown / stale | uncertain / subdued | no progress claim | `Status unknown` or stale age |

Keep the pose recognizable when a bubble is hidden. Do not make a celebratory animation imply task completion if the actual state is only “delivered, waiting for review.”

### 2. Main panel: task-family workspace

- Header: selected parent task, task counts by state, and a clear switch to the current spatial/focus view.
- Tree: parent followed by expandable child tasks. Each row shows task title, task state, linked worker pet(s), and compact PR/CI/deployment status.
- Unlinked work: show unassigned tasks and workers with no proven task link in explicit groups; do not omit them from the tree/fleet overview.
- Detail: selecting a task opens its existing progress detail; selecting a worker opens the existing session detail. Preserve deep links and keyboard navigation.
- Density: default to a readable shallow tree; allow collapse by parent and keep long child names from displacing status cues.

### 3. Desktop companion: persistent OS overlay

- Place the fleet along the top edge of the primary display initially, above ordinary application windows. Keep it present while switching apps; test Spaces and full-screen behavior against the intended macOS versions.
- Show one compact pet per tracked worker. Keep a stable session identity as the worker moves between tasks. Provide overflow that still indicates the number and state mix of hidden-by-scroll workers; never silently drop entries.
- Allow drag to reposition, click to open the worker, and a menu-bar control to hide/show, pause bubbles, enter quiet mode, or quit.
- Preserve click-through everywhere outside actual pet/bubble/control hit areas. The overlay must not turn the whole screen into an input-blocking window.
- If the primary display is disconnected or geometry changes, reposition the rail into the visible work area and retain the user's placement preference where possible.

### 4. Progress bubble behavior

- Drive bubble content from the latest meaningful progress item for that worker, not from an invented summary. Keep the source event/task available when the user clicks through.
- Stagger announcements across workers. Show one bubble at a time by default, remain long enough to read, then fade; pause while the user is interacting with a bubble.
- Do not repeat unchanged text on every poll. A new meaningful event can trigger an announcement; a configurable low-frequency rotation can resurface current progress for workers that have not had a new event.
- Keep blocked and human-action-needed messages more prominent than routine progress, but do not let one blocked worker permanently suppress all other workers.
- Provide global quiet mode, pause/resume, and a cadence setting. Honor system reduced-motion preferences and avoid audio by default.
- Use short, privacy-aware text. Never display transcript excerpts, tool arguments, secrets, or permission payloads in the desktop bubble.

### 5. Interaction and accessibility rules

- Clicking a pet opens that worker; clicking its bubble opens the referenced task/event. A click must not be confused with long-press drag.
- Hover/focus can pin a bubble temporarily so it can be read without racing its timeout. Keyboard focus should expose the same status and actions as pointer hover.
- State must be identifiable without color or motion. Use text and distinct icon/shape alongside color.
- Respect reduced motion; in that mode use static pose changes and bubble fades only if permitted by the platform setting.
- Keep controls discoverable but quiet: small overlay affordance and equivalent menu-bar actions.

### Acceptance criteria

- A user can switch between at least two applications and still see the worker fleet above app windows; behavior in Spaces and full-screen is recorded for supported macOS versions.
- Every tracked active worker has a visible or reachable pet and a readable state; overflow never silently hides workers.
- Worker state remains understandable with animation disabled and without color perception.
- A progress bubble identifies which worker/task it belongs to, shows a source-backed latest update, does not repeat unchanged copy, and opens the relevant detail when clicked.
- Permission-blocked, waiting-for-reply, delivered-for-review, stopped, stale, and unknown are visually distinguishable.
- Click-through outside controls remains functional; click, hover, bubble pinning, and long-press drag do not conflict.
- Global hide, pause, and quiet-mode controls are available from the menu bar.
- Missing or ambiguous task-worker links are visibly labeled as unlinked/unknown rather than inferred.

## UI/UX design decisions

- Keep the task tree and worker fleet as two connected views: task parent/child structure answers “what work belongs together”; pet identity answers “which worker is this?”.
- Show worker status in text and icon/shape as well as color or animation. Respect reduced-motion preferences.
- Never hide an active worker because it has no task link. Give unlinked workers and unassigned tasks explicit homes in the panel.
- At high worker counts, use a compact, horizontally scrollable or collapsible top strip. Do not silently truncate the fleet.
- Provide distinct select/open behavior: selecting a pet opens the worker; selecting a task shows its linked workers and progress. Hover details should not be required to discover a blocked or waiting state.
- Keep the existing focus scene available as an alternate during rollout.

The data contract and authoritative worker-to-task link are tracked separately in [GitHub issue #4](https://github.com/Leon180/chill-work/issues/4). The UI should render missing/ambiguous links as such and never infer them from names or free-form summaries.

## Implementation sequence

### Phase 1 — define interaction prototype

- Use the Task tree + worker pets direction as the baseline; agree the state language, top-edge density, bubble timing, and control behavior in a reviewable prototype.
- Walk through the state and acceptance cases above before connecting the live feed.

### Phase 2 — panel task tree

- Extend task progress normalization to retain parent and subtask relationships without changing existing task progress calculations.
- Build the tree view with expand/collapse, status counts, worker chips, and existing PR/CI stages.
- Keep standalone tasks and workers without task links visible in separate root groups.

### Phase 3 — desktop fleet overlay

- Change the web view to consume the fleet contract and shared actor assignment.
- Implement top-edge strip layout, compact labels, overflow handling, selection/deep links, pause/hide, and reduced-motion handling.
- Keep transparent hit-testing: only pet/strip controls receive clicks; the rest of the screen remains click-through. Revisit 30 Hz hover polling because the existing README notes that a first click can be swallowed.

### Phase 4 — usability and rollout

- Review the information hierarchy and interaction with working/waiting/blocked/delivered/stopped/unknown states, no-worker tasks, multiple workers on a task, and missing task links.
- Manually check normal windows, multiple Spaces, full-screen apps, Stage Manager, display reconnect/resolution changes, and menu-bar hide/pause.
- Roll out behind a preference flag; retain the existing focus scene until the tree and overlay mappings are stable.

## Risks and decisions

- **“Always visible” has a platform boundary.** The UX target is above app windows during app switching, across Spaces, and over full-screen apps where macOS permits it. Test the target on supported OS versions; system UI may still take precedence.
- **Progress bubbles can become noise.** Announce meaningful changes, stagger them across workers, suppress repeats, and make cadence/quiet mode easy to control.
- **Task-worker linkage quality affects UI trust.** The UI should clearly show when the data layer cannot prove a link; the data work is tracked in GitHub issue #4.
- **Crowding:** one pet per worker can overwhelm the desktop. Start with compact status chips and user-controlled density; do not drop workers silently.
- **Identity consistency:** localStorage scoped to the web view may differ between the panel and pet app. Shared preference storage is needed before claiming “same pet everywhere.”
- **Accessibility:** labels and state text must work without color or animation; allow pause/hide without quitting the app.

## Current code anchors

- Desktop shell: `pets/ChillPets/Sources/ChillPets/main.swift`
- Desktop page and mapping: `panel/pets.html`, `panel/js/pets.js`, `panel/pets.json`
- Worker snapshot: `panel/panel.py` (`state()` / `_snap()` / `/api/state`)
- Task hierarchy normalization: `panel/tracking_tree.py`
- Task progress view: `panel/progress.py`, `panel/progress_sources.py`
- Main-panel actor assignment: `panel/panel.html` (`actorForTask`, `World.assignActors`)
