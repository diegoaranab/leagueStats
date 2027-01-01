# Flex / Clash recovery

## Reading a publication

Always read the current `meta.availability` and `data` first. They describe
the attempt, including empty arrays and its original failure. The optional
[recovery v1 extension](DATA_SCHEMA.md#teamplay-recovery-v1) describes presentation.
A populated current lane wins, including a single eligible champion, limited
patch coverage or a verified cache selected within 48 hours of download.
Neither a filter with no results nor the absence of an Easy assignment
changes the source.

For a partial ranking, use the newest intact block for each missing role.
For a declaration, prefer the latest complete five-role publication as one
unit. If there is none, use only independently supported roles. Keep the
newer individual blocks even while an older complete draft is on screen.
An update to one lane immediately replaces its historical presentation.
The key is Teamplay, region, exact tier, window and role. The original
Teamplay generation determines age, including across a ranked season change.
There is no ranking TTL. The 48-hour CSV selection limit is unchanged.

Results derives one display pool before sorting or filtering. It shows
the original ranking date, previous season when applicable, current reason
and a dated Draft. Expand the notice for UTC times, coverage and a path to
Solo. A historical current-patch ranking describes the patch at that date.
The latest valid Oracle file record and the latest included match use
[separate scopes](DATA_SCHEMA.md#competitive-sample-and-solo-inputs). Mixed
sources disable the five-role calculation. An all-current or complete
historical pool still goes through the existing optimal Easy assignment.
HTTP and malformed responses use the normal request handling. Retry only
reloads static JSON.

## Generation, verification and operations

1. Both workflows restore a separate Git archive or validated Pages parent.
   Pin its byte digest and the branch revision before acquisition. Exit 3 of
   the matrix validator denotes rejected content. Storage and Git errors
   stop the operation. The Solo-only artifact and eligible history writer
   remain independent of everything below.
2. The [publisher](../tools/scraper/src/loltee_scraper/publish_teamplay.py)
   validates current joins and scoring in isolation. A classified computation
   failure discards every staged context before recovery. A failure while
   reading evidence, resolving history or sealing the output fails the job.
3. Validate the prior matrix as a whole, including its manifest and common
   batch, source, coverage, current Solo joins and retained evidence. Reuse
   the bounded v1 reserves. A v1 writer has already searched missing contexts,
   including negative results. With a legacy or absent parent, walk
   `git rev-list --first-parent <pinned SHA>` for unresolved contexts.
   Deepen shallow history on demand, doubling the depth and keeping the
   same SHA. Inspect each candidate at most once per walk. A declaration
   or picks in another context cannot end the search. Compare embedded
   reserves by their own generation. Continue until a direct complete
   publication for each pending context or the root. Missing Git objects
   and access failures propagate. Inspect the log for rejected revisions.
4. Phases 1 and 2 are readable for restoration. Their Teamplay files lack
   an explicit professional season and evidence of the shared row filter.
   They cannot establish an original ranking for this policy. For example,
   `18a780954f04c61da17e8926a2fbddd88b41a9d4` includes six LAN Iron 7d
   ADC picks in a 463-game slice. The corrected 440-game publication
   `0d32a8665878b99ecd2dd02eef191b22424035d5` excludes 276 rows from
   outside the configured season and has no current ADC input. Do not
   attribute a season from the commit timestamp or reuse the 463-game rows.
   Phase 3 provides an explicit contract, checksums and original Solo
   evidence. Its omitted normalization maxima permit consistency checks
   against rounding intervals, not recovery of unpublished match records.
5. Validate the assembled matrix before the atomic rename and again with
   replacement protection. Preserve the previous complete set and each
   role's original date and content. Only a newer valid ranking may
   replace them. The selected artifact's digest includes the manifest.
   A validated Pages-only parent is preserved as an ancestor during
   bootstrap. The writer checks the pinned revision and main before a
   normal fast-forward push. An interrupted Pages deployment can leave
   the branch ahead. Restore from that branch on the next run.
6. Review current and served counts separately. A missing role, outage,
   historical presentation or cache cannot establish season readiness.
   Preview has read-only permissions. An eligible live preview still needs
   independent season and coverage review. Neither active selector changes
   here. No history observations arise from the reserves.

The trust boundary is the validated, pinned operational branch or same-origin
Pages release, the generation job and the digest-pinned artifact transfers.
Checksums detect accidental corruption. They cannot authenticate a hostile
replacement of every trusted input and its manifest. Keep the branches,
workflow permissions and deployment provenance protected. No private CSV
or credential travels in the snapshot. A run can read a long ancestry once
during migration. Ordinary v1 resolution uses the parent matrix alone.

## Verification and rollback

Use disposable directories. Run the CLI without installed dependencies to
check a pinned release, including all originals.

```bash
scratch=$(mktemp -d)
matrix=(--regions na lan las --tiers iron bronze silver gold platinum emerald diamond master
        --windows current 7d 14d --lanes top jungle middle bottom support)
base=$(git rev-parse origin/production-data)
git archive "$base" data | tar -xC "$scratch"
python3 -S .github/scripts/validate-production-data.py --previous --root "$scratch/data" "${matrix[@]}"
```

For an isolated refresh add `--previous-root "$scratch/data" --revision "$base"`
to the [publisher command](../tools/scraper/README.md). Validate the result
with `--generated --protect-root "$scratch/data"` and the same dimensions.
Use `--complete` to require all Solo lanes fresh. `--require-teamplay`
requires some current Teamplay picks. It cannot determine whether a specific
role or complete five-role source survives.

Before a rollback pin main, both operational branches and Pages. Test the
target reader and validator against the **exact** proposed artifact. Phase 3
Angular ignores the new sibling and keeps showing the current picks or its
normal failure state. Its validator rejects the additional manifest fields.
Keep the v1 writer and validator for a reader-only rollback. Prefer a reviewed
forward fix. A full rollback requires a separately reviewed compatible writer
and migration that preserves the reserves and demonstrates compatibility
before deployment. Never strip history in place, force a push, backdate a
sample or replay a historical CSV. Verify the next Pages release, branch
tip, and eligible Solo history write independently.

Phase 5 adds optional provenance to v1. For a UI rollback the Phase 4 reader
can still resolve these datasets. Keep the compatible publisher **and**
validator, including the validation code used for snapshots, previews,
Pages recovery and hidden originals. Phase 4's strict metadata allowlist
rejects the new shapes. Reverting only the writer would also discard the new
facts on subsequent generations. Rehearse `--previous` and `--generated`
with `--protect-root` on isolated copies before changing production.
