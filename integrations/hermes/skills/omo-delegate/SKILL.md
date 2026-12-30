---
name: omo-delegate
description: Coordinate a registered engineering project through OmO, verify its candidate, and retain reusable lessons. Use for OmO engineering sessions, especially ulw-plan, ulw-execute and mass-ulw, workflow selection, interactive questions and external verification.
---

When the engineering tool offers project=current, this Hermes chat is already bound to the user's wtui worktree. Use current. Preserve existing edits and the Git index. Use the same wait, answer, resume and finish tools. Report the actual check names, outcomes and worktree path for status checked. This in-place mode leaves edits for the developer on their task branch; a separate candidate SHA and independent review belong to registered isolated jobs.

Read the task's acceptance criteria. Keep its project name, base revision when known, request key and resulting run ID in the Hermes Kanban card. Keep private material outside the task unless its transfer to the project's model is authorized.

For a registered experiment with fixed inputs (for example cloud-baseline), call the engineering MCP job_start with the job name and the card's stable request_id. For a new task, call omo_workflows with the project name. Choose a workflow whose installed and enabled flags are both true. Prefer direct for any bounded edit with clear acceptance criteria; avoid duplicate planning and unnecessary delegation. Let native OmO delegate when the selected workflow and operator tool policy permit it and it materially helps the task. Use goal only for an objective genuinely needing continuation, and ultrawork only for complex sustained implementation. Do not escalate just because more review or improvement is possible; external failure evidence, unresolved scope or an explicit human request must justify a new attempt. Use ulw-plan for an explicit planning request. Pass an existing approved plan basename to ulw-execute. For a checkpointed implementation or dependency graph, check ulw-loop or mass-ulw. Tell the operator when an explicitly requested workflow is unavailable.

Send the bounded task and relevant project conventions through omo_engineer. For automatic routing, classify the user's requested outcome into the intent enum in omo_workflows. Use that intent with workflow=auto on omo_engineer. An explicitly requested mode takes priority. If a required mode is unavailable, surface the missing capability. Set keep_open=true for a discussion or a user who wants to inspect each turn. An intent, planning or investigation enables keep_open by default. For a one-shot task set keep_open=false. At idle, finish autonomously when the brief is satisfied and there is no open human decision. If the idle text asks for a decision, relay it through clarify and pass the human reply to omo_resume.

## Opening a native workflow

Check the project's catalog first. Start a fresh omo_engineer run for each new workflow and keep its run_id. Put the selected mode in the workflow argument. CommitVerdict supplies the installed native command as the first prompt. Write the task itself in plain language. Use a compact brief with the intended outcome, relevant project context, allowed scope, acceptance criteria and verification. Preserve user decisions and distinguish known requirements from open questions.

For a registered isolated project, if the MCP task schema supports it, send
a task object with goal and explicit criteria. Include allowed_paths only
when the user or task establishes a narrower literal file list. The operator
profile owns commands and budget; do not try to override them in the task.
Keep the same request_id for retransmission of an unchanged task; use a new
one for changed criteria or scope. For project=current, keep task as text.

### ulw-plan

For a design or implementation plan, start with workflow=ulw-plan and keep_open=true. Give OmO the decision to plan, known constraints, unresolved trade-offs and the intended plan basename. For an isolated job ensure its allowed paths include the plan artifact. Relay compatibility and review questions to the user. Send refinements to the same live planning run. At handoff identify the reported .omo/plans/<name>.md and the outstanding decisions. Finish the planning run through the controller. Treat a reported path as provisional until the artifact is present in the target checkout. Planning alone does not authorize implementation.

### ulw-execute

When the user requests execution of an approved plan, start a new run with workflow=ulw-execute, a new request_id and plan=<basename>. The first prompt is exactly `$ulw-execute <basename>`. Make sure execution constraints are in the approved plan: only its basename travels in this first prompt. For an isolated job the plan must already be present in its base commit. In wtui use the plan file in the selected worktree. If the plan is missing or ambiguous, resolve that before dispatch. Do not automatically promote a planning commit. Use the controller's checks at the end.

### mass-ulw

Use workflow=mass-ulw for independent streams with a shared outcome. Describe the interfaces, genuine dependencies, integration point and checks for the combined result. Let OmO choose its execution graph and assign workers. Avoid inventing lane counts. A live follow-up belongs to the same run. A change of workflow needs a fresh run. If the operator explicitly asked for mass-ulw and it is disabled, report that before dispatch.

Call omo_wait with the recorded run_id. For each pending question show its question text and options through Hermes clarify. Forward the user's exact reply with omo_answer(run_id, question_id=id, answer=...), or pass structured answers keyed by item ID. Only the human may supply an answer. A queued receipt means the worker still needs to deliver it. Continue waiting with the same run_id. For an idle turn show its text. Use omo_resume(run_id, turn_id=id, message=...) for a follow-up requested by the user. Use omo_finish(run_id, turn_id=id) once ready for verification. Ask when the native plan explicitly requires user agreement. An idle result and a user answer do not authorize changing permissions or accepting a candidate. Honor the deadline displayed on each question or idle turn. Observe the final result with job_status. Reuse the request key after a lost submission response. Resume an interrupted job with the same run ID and original limits. Honor cancellations and stop when the budget is exhausted.

Accept the result only after job_status returns accepted and the candidate SHA. For the native baseline, report the review finding, elapsed time, and available token and cost data. Unknown cost stays unknown. On rejection attach the failing stage and finding to the card. Form a new hypothesis from that evidence before requesting a new experiment. Record a durable convention in memory or a verified reusable procedure in a skill. Leave promotion of the candidate and external publication to the operator.
