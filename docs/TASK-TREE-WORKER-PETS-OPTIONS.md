# Task tree + worker pets: three UX plan options

Date: 2026-10-21

## Shared product requirements

All options preserve the same core direction:

- The main panel supports a task-family tree: parent tasks, subtasks, task progress, and worker identity.
- A native macOS desktop companion stays above application windows while the user switches apps; Spaces and full-screen behavior are explicit validation targets.
- Every currently tracked worker has one stable pet identity and a glanceable state, including working, waiting, permission-blocked, delivered, stopped, and unknown/stale.
- Pets communicate state through pose/motion plus readable labels and non-color cues. Respect reduced motion.
- Speech/thought bubbles periodically surface latest meaningful worker progress. Avoid fabricated status and unchanged-message spam; provide pause/quiet controls.
- Missing or ambiguous task-worker links remain visibly unlinked; the UI must not guess. Data work is tracked separately in [GitHub issue #4](https://github.com/Leon180/chill-work/issues/4).

Options differ in where attention goes, how bubbles are scheduled, and how much of the task tree and pet world are visible at once.

## Option A — Ambient Fleet Board

### Experience

The desktop overlay is the primary glance surface: a persistent top-edge parade of all worker pets with a compact state label. Pets use distinct idle/work/wait/block/delivered poses. Bubbles rotate across workers on a gentle cadence; meaningful new events can move a worker forward in the queue. A bubble stays visible for a readable interval, then folds away. The main panel opens to the full task-family tree and detailed progress.

### Interaction

- Click a pet to open its worker detail; click its bubble to open the linked task/event.
- Hover or keyboard-focus a pet to pin its current bubble temporarily.
- Horizontal overflow preserves every worker; the rail indicates additional workers and state counts.
- Menu-bar controls: show/hide, pause bubbles, quiet mode, and display density.

### Delivery outline

1. Define compact pet state language and fleet rail density.
2. Build the main panel task tree and worker/task navigation.
3. Build the top-edge fleet rail and bubble rotation queue.
4. Tune cadence, overflow, reduced-motion, click-through, and cross-app behavior.

### Strengths

- Strong “all agents at a glance” fit; worker state stays visible while switching apps.
- Makes worker pets a clear, persistent product identity.
- Rotating bubbles make otherwise hidden progress discoverable without opening the panel.

### Tradeoffs

- Highest risk of visual noise or covering useful app content, especially with many workers.
- Periodic bubbles may interrupt focus even when nothing urgent happened.
- Needs careful spacing and overflow design to avoid a long, crowded top bar.

## Option B — Comic Progress Broadcast

### Experience

All worker pets remain visible in a compact always-on-top rail, but only one worker speaks at a time in a larger comic bubble. The broadcast focuses on the latest meaningful progress, with urgent human-action states promoted ahead of routine updates. A small queue/progress marker communicates that other workers have updates. The main panel remains the place for the task tree and full history.

### Interaction

- Bubble rotates through workers with new meaningful updates; do not repeat unchanged content.
- User may tap a pet to select it as the speaker, pause the broadcast, or open its detail.
- Blocked/permission/request bubbles use a distinct frame/icon and remain until acknowledged or superseded, while the rest of the fleet stays visible.
- Menu-bar controls: pause, quiet mode, cadence, and hide/show.

### Delivery outline

1. Define what counts as a meaningful update and bubble priority rules.
2. Build the task tree with source-linked progress entries.
3. Build the all-worker rail plus single-speaker bubble queue.
4. Tune urgency fairness, reading time, pause behavior, and privacy-safe copy.

### Strengths

- Most expressive and readable progress narration; one message has room for useful context.
- Less simultaneous clutter than giving every worker a bubble.
- Supports a clear visual distinction between ordinary updates and requests for the user.

### Tradeoffs

- Only one update is immediately readable; users may miss other agents’ progress if the queue is too slow.
- Priority rules can make routine workers feel invisible or make urgent updates dominate.
- Bubble behavior and timing are more complex to explain and tune.

## Option C — Task Tree Command Center + Quiet Pet Rail

### Experience

The main panel is task-first: a dense but readable, expandable task-family tree with linked worker pets, task state, PR/CI/deployment signals, and a worker-without-task group. The always-on-top rail is deliberately small and calm: every worker’s pet and concise state are visible, while speech/thought bubbles appear only on meaningful change or when the user selects/focuses a pet. A subtle “updates waiting” indicator signals new progress without constantly rotating messages.

### Interaction

- Click a pet to open worker detail; click a task row/pet chip to cross-highlight worker and task.
- On a new update, show a short bubble briefly; selecting/focusing the pet pins the latest bubble.
- Task tree supports expand/collapse, state filters, keyboard navigation, and a preserved alternate focus-scene view.
- Menu-bar controls: hide/show, quiet/pause, and compact/expanded rail.

### Delivery outline

1. Validate tree hierarchy, worker chips, empty/unlinked groups, and keyboard flow.
2. Implement task tree with existing progress details and clear cross-navigation.
3. Implement compact OS overlay rail with event-triggered bubbles and an update indicator.
4. Validate desktop visibility, focus interruption, overflow, accessibility, and app switching.

### Strengths

- Lowest interruption and screen-coverage risk while keeping the entire worker fleet glanceable.
- Task hierarchy remains the main organizing model, which suits task-centric work review.
- Bubble policy is simpler and easier to control than a continuous broadcast.

### Tradeoffs

- Less lively; pets may feel like status icons unless pose/character design carries enough personality.
- Progress is less discoverable if the user ignores short event-triggered bubbles.
- Requires opening the panel more often to understand broader progress across a task family.

## Comparison at a glance

| Dimension | A · Ambient Fleet Board | B · Comic Progress Broadcast | C · Task Tree Command Center |
|---|---|---|---|
| Fastest fleet scan | Strong | Strong | Strong |
| Progress narration | Rotating across pets | One expressive speaker | Brief on change/selection |
| Desktop interruption | Highest | Medium | Lowest |
| Task-family emphasis | Panel view | Panel view | Primary view |
| Crowding risk | High | Medium | Low |
| Best fit | Ambient awareness | Engaging progress storytelling | Calm task-centered work |

## Shared validation checklist

- Switch between multiple apps; verify the rail stays above app windows. Record Spaces/full-screen behavior on supported macOS versions.
- Check workers in working, waiting, permission-blocked, delivered-for-review, stopped, and unknown/stale states.
- Check many workers, no linked tasks, multiple workers per task, and tasks without workers.
- Verify bubbles are readable, source-backed, non-repeating, and open the right worker/task.
- Verify no-color/no-motion comprehension, keyboard access, click-through, drag, hide, pause, and quiet mode.
- Confirm the overlay never silently drops a worker and does not block ordinary interaction outside its controls.

## Review request

Review all three options comparatively. Call out evidence-backed pros/cons, risks the plans miss, and which option best serves “see every agent’s status while I switch apps” without creating too much interruption. Do not implement code or choose on the user's behalf.

## Verification against current implementation

Checked against the repository on 2026-10-21:

- The desktop shell already creates a floating `NSPanel`, joins all Spaces, opts into full-screen auxiliary behavior, and defaults to click-through. It currently covers only the primary display. This confirms the native-overlay approach is already present, while the exact cross-app/full-screen behavior still needs on-device validation.
- `panel/js/pets.js` currently reads `/api/open-items`; `panel/pets.json` filters to owner `you` or red severity, caps display at 12, and defines one shared actor. So none of the three options’ all-worker fleet behavior or stable per-worker desktop identity exists yet.
- The main panel already assigns actors by session and persists assignment preferences in browser `localStorage`; that storage is separate from the desktop WebView. A shared identity preference is needed for consistent characters across both surfaces.
- Task progress `/api/progress` is currently a flat ticket list. ClickUp tracking has a subtask tree model, but the progress view does not yet preserve the hierarchy needed by the proposed task tree.
- The worker snapshot `/api/state` already includes operational groups and session rows. That supports a complete status rail, subject to checking hidden/closed-session policy and the endpoint’s display-safe fields.
- The shell polls pointer hover at 30 Hz to toggle click-through. Existing project notes warn the first click may be swallowed; the demo plan keeps hit targets narrow and calls this out for desktop verification.

## Verified synthesis — plan to build

Combine **C's task-tree-first panel**, **B's single-speaker comic bubble**, and the all-worker presence from **A**, presented as desktop companions rather than a status rail:

1. Main panel: expandable task-family tree with compact status/progress, linked worker pets, keyboard navigation, cross-highlighting, and explicit groups for unlinked tasks/workers. Keep the existing focus scene available as an alternate.
2. OS overlay: every tracked worker gets an independent, draggable pet in the desktop area. Default to gentle wandering; offer a seated row and corner mode. Keep a concise state label with each character and one speaker bubble at a time. Aim to remain above apps while switching; validate Spaces/full-screen on-device.
3. Progress narration: meaningful new updates enter a fair queue, with an adjustable low-frequency refresh to periodically surface the latest progress even when a worker is quiet. Suppress unchanged content. Blocked/user-action bubbles are prominent and can be acknowledged or snoozed, but must not starve routine updates.
4. Crowding controls: when many workers are active, provide row/corner modes and a roster view so characters remain easy to find without requiring a permanent strip across the desktop.
5. Noise controls: bubble pause, quiet mode, cadence setting, and reduced-motion behavior. Pet state remains readable without motion/color. Bubbles stay short and source-linked.
6. Task-tree clarity: parents show aggregate counts separately from worker status; filters show active state and result counts; selecting a worker locates/highlights its task rows without implying one-to-one assignment.
7. Data dependency: use explicit links only; show unlinked/ambiguous items honestly. The authoritative relationship is tracked in GitHub issue #4.

### Verification result

- Reviewer IA: C strongest for navigation and trustworthy hierarchy, with filtering/expansion clarity risks.
- Reviewer overlay: B closest to the requested periodic comic updates; C is the quiet fallback; A carries the most interruption risk.
- Reviewer product/MVP: B closest to the stated vision if the queue is fair and configurable.
- Reconciled decision: take C's task-first organization, B's single-speaker periodic narration, and A's requirement that the whole fleet remains represented. The combined plan mitigates cons with overflow roster, fair non-repeating bubble queue, urgent-event acknowledgement/snooze, and explicit parent/child/worker distinctions.

### Build sequence

1. Build an independent interactive demo from this combined plan, using sample data and controls for states, bubble cadence, quiet/pause, task expansion, and overflow. Do not connect it to or restart the running Chill Work process.
2. Review the demo against the shared validation checklist and tune the layout/interaction.
3. Implement the reviewed UI in the product. Keep live task-worker association dependent on Issue #4; render unlinked state meanwhile. Task hierarchy data remains tracked in Issue #5.

### Build status

- Implemented independent desktop pets positioned by the shared Stage/Actions/Appearance engine, preserving the existing character motion while using desktop roam bounds. The bubble combines worker progress from `/api/state` with open decisions from `/api/decisions`; human-action decisions stay pinned until answered or explicitly hidden, and can be answered from listed options. The native floating window remains the existing macOS topmost shell.
- Implemented explicit-only hierarchy rendering and confirmed worker chips in `panel/js/progress.js`. When hierarchy fields are absent, tickets stay flat with an explanatory note; unlinked workers remain visible separately.
- Added the standalone review demo at `demo/task-tree-worker-pets.html`, updated to the desktop-companion interaction model.
- No server or currently running Chill Work process was restarted as part of this UI work.

### Desktop pet direction update — 2026-10-22

The desktop companion should feel like a character living on the desktop, following the interaction model in [Character House](https://www.4gamers.com.tw/news/detail/82229/character-house-desktop-companion-steam-demo-nearly-30000-players): several independent characters stay visible and retain their existing action and movement behavior while the stage changes to the desktop. Keep the worker status legible on each pet. A single semi-transparent progress or thought bubble stays attached to its speaker, chooses among the top, bottom, left, and right positions to fit the viewport and avoid nearby pets and controls, and always renders above the other pets. This keeps the task tree as the main panel's organizing view.
