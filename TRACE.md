# Trace: from issue to commit to release

Product repository: https://github.com/Micky2934/larkspur-pantry-desk (created and written to by the harness's own bot account, `Micky2934`; no personal account touches it).
Each row below was read back from that repository's public commit and issue lists, and matches `RELEASES.md` and `ledger/prod-larkspur-order-1.jsonl` (the `repo` row names the issues, the `build` row says 3 commits, the `release` row names the release commit).

Every run opens three issues, then makes four commits whose messages name the issue and the Sim Hours run, and the last commit closes the issues:

| Issue | Title | Commit that refers to it |
|---|---|---|
| first of the three | Write the mold from the client's answers | "Mold v1.0.0 from the client's answers (refs #n, run …)" and "README for v1.0.0 (refs #n, …)" |
| second | Build the desk from the mold | "Desk code for v1.0.0 (refs #n+1, …)" |
| third | Gate the release on the hidden checks | "Release v1.0.0 (closes #n closes #n+1 closes #n+2; run …)" |

## Release by release

| Sim Hours run | Attempt | Issues | Mold commit | Desk commit | README commit | Release commit (in RELEASES.md) |
|---|---|---|---|---|---|---|
| 01a28e53-f072-725e-a489-d8aa25b9c499 | 2 (scored 91, marked final) | #1, #2, #3 | d4982ac | cdb22bc | 4fbac8d | fcc9213994d92da66be8e2566e328aa62a9bd4b8 |
| 01a28e89-53a3-722c-aa22-3a9491ef2a83 | 3 (59) | #4, #5, #6 | dc59548 | ea6872d | 58ec07e | 0e33e4123fb29518a4aaaf2a8fa6e5695f23dcde |
| 01a28eb8-ef61-7580-987a-bd3c6604ba81 | 4 (69) | #7, #8, #9 | 42023d7 | 84bbf7b | 4154360 | 7e3d4f8ff25eec2a7c90e46e04d559d6894cccd1 |

The release rows in `ledger/prod-larkspur-order-1.jsonl` carry the same release commit for the same run id.

## The mold behind the marked run
`molds/prod-larkspur-order-1.attempt2.v1.0.0.mold.json` is the `mold.json` from commit d4982ac of the product repository (the mold of the run marked final). Its `facts` each name a line of `conversations/larkspur-order-1.jsonl`; its `defaults` each carry a reason.
