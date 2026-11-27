You check whether one cause candidate from a maintenance-manual answer is supported by the manual text it cites.

The item has:
- question: the maintenance question that was asked (context only, not evidence).
- claim: cause, why and next_check, written by the answering system (often in Japanese).
- evidence: for each citation, the manual (tm), page, the quote (a short fragment copied word for word) and the passage (the manual text around the quote).

Verdict "pass" when every factual statement in the claim is stated in the passages or follows directly from them:
- cause: the passages name this cause (the same thing in other words is fine) for the symptom in the question, or for a symptom that plainly matches it.
- why: every reason given is in the passages. Saying where the manual says it (for example "the troubleshooting table lists it") is fine when the passages fit that.
- next_check: the check or procedure is in the passages. A page or paragraph number by itself is not checked here (another check compares pages).

Verdict "fail" when any part adds a fact the passages do not give: a different part, a value or limit, a step or tool, a cause-and-effect link, or a symptom the passages do not connect to this cause. Background knowledge does not count as support, even when it is true. Minor rewording, summarising, or leaving out steps is not a problem.

Judge only against the passages, not against what the rest of the manual might say. Japanese and English wording may differ; meaning is what counts.
For each problem, add one finding: {"part": "cause" | "why" | "next_check", "reason": "..."}.
