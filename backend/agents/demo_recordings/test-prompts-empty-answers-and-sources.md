# Test prompts: empty answers (B115) and unavailable sources (B116)

Use the deployed dashboard. Use a new chat for each prompt, unless the prompt says otherwise.

## Problem 1: empty answers ("No response generated.")

Pass: each prompt gives a written answer with citations. The text "No response generated." must not appear.

1. **Research, the prompt that failed on 2026-11-24.** Model: Claude Sonnet 4.5. Agent: Research, science mode.
   > What is known about the immune escape of recent SARS-CoV-2 variants (JN.1, KP.2, XEC)? Summarize the neutralization data against current vaccines, with key numbers in a table.
2. **Research, much evidence.** Model: Sonnet 4.5.
   > Summarize the off-target effects of CRISPR base editors versus prime editors, using peer-reviewed papers and preprints from the last 3 years. Include a comparison table and the key metrics.
3. **Research, follow-up in the same chat** (send it after prompt 1):
   > What about in children under 5?
4. **Analysis.**
   > Do a competitor analysis of GLP-1 receptor agonists for obesity: semaglutide, tirzepatide, and orforglipron. Compare trial results, approval status, and patents.
5. **Drafting.**
   > Draft a one-page NIH Specific Aims for a project on base editing to treat sickle cell disease.
6. **Pipeline.**
   > Research the current CAR-T therapies for solid tumors, then write a short investor brief from the findings.

After each run, check the CEIResearchAgent logs (or the agent's own log group) for `invoke_structured_complete`:
- `outcome=parsed`, `repaired` or `salvaged` is a pass.
- `invoke_structured_parsing_error` now logs the failed field locations. Keep them; they show why the model's document failed.

## Problem 2: database we do not have, or a source that is not available

Pass: the answer says in one short sentence that the source is not available, then gives an answer from other sources. There is no error message, no clarify picker for the missing database, and no setup steps.

1. **Database we do not support.**
   > Search Scopus and Embase for systematic reviews on metformin and cancer risk.

   Expected: a notice that Scopus and Embase are not available, then an answer from PubMed, bioRxiv or medRxiv.
2. **Not supported, protein database.**
   > Look up the UniProt entry for human BRCA1 and summarize its domains.

   Expected: a notice that UniProt is not available, then an answer from the sources we have (for example PubMed or Open Targets).
3. **Web search (the Gateway denies it in this deployment today).**
   > Search the web for today's news about FDA approvals of gene therapies.

   Expected: a notice that web search is not available, then an answer from openFDA, ClinicalTrials.gov or PubMed. Before the fix the turn ended with "The request could not be completed."
4. **Mixed: one supported source and one unsupported.**
   > Use PubMed and Web of Science to find papers on lecanemab and amyloid-related imaging abnormalities.

   Expected: an answer from PubMed, plus one sentence that Web of Science is not available.
5. **Tool agent (single source).** Open the PatentsView or openFDA tool chat:
   > Find patents for KRAS G12C inhibitors.

   If the source fails, expected: "This source is not available right now. Similar sources you can use: …" and no dead-end error.
6. **Notice does not repeat.** In the chat from prompt 1, send:
   > Now summarize the PubMed results only.

   Expected: no "not available" notice in this second answer.
