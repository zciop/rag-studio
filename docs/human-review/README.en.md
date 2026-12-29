# Human review kit

[한국어](README.md)

**Current state: 0 real participants. Human scores and agreement are not measured.**
This folder holds only the material for a review. There are no results from people yet.

## Contents

- `fixture.json`: 20 questions with answers from two setups.
  - The questions and documents are made-up company rules written for this repository (`backend/src/rag_studio/samples`). They do not come from a real company or person and contain no personal data. They are in Korean.
  - The answers come from real local runs of the extractive answerer, with no paid or external calls. The two setups differ only in the number of search results (k=1 and k=5).
  - `null` means the setup declined to answer. People are not asked about it.

## How to run a review

Run these in the repository folder. Set `--out` to an empty folder outside the repository.

```
uv run python scripts/studio_human_review.py forms --kind study --raters 3 --out <folder>
```

- Each rater gets a folder such as `<folder>/forms/P-01`. Send only one HTML file from that rater's folder.
- `<folder>/key` holds the answer key, which shows which setup wrote each answer. Do not give it to raters.
- Raters open the HTML file in a browser, choose verdicts and return the saved response file. The form does not use the internet.

Count the returned files:

```
uv run python scripts/studio_human_review.py score --people --key <folder>/key/answer-key.json <response files>
```

This prints the number of raters, responses and missing answers, the score per setup, and rater agreement. Without responses, `score` prints 0 real participants and `NOT_MEASURED`.

To test only the process, make forms with `--kind rehearsal`. Rater codes then start with `TEST-01`, and the responses never count as participants or scores.

In the app, "Human review" on the page of a study that evaluated answers does the same.

## What the form hides

- It does not show which setup wrote an answer, how many setups there are, the reference answer or automatic scores.
- The order differs for each rater and is not grouped by setup.
- If both setups gave the same answer with the same evidence, it is asked once and counted for both.

## Limits

- `fixture.json` is public and shows which setup wrote each answer. A rater who reads it is no longer blind. For people who can see the repository, use forms from a new study made in the app.
- Two answers to the same question can appear in one form. Raters may guess a difference from answer length.
- Names of people are not hidden automatically. Check forms made from your own sources before you send them.
- `--people` and the checkbox in the app are only a statement by the person who imports the file. The program cannot prove that a person responded.
- Twenty questions are enough to check the form, not to say which setup is better.
- Alpha is Krippendorff's alpha on an interval scale: correct 1, partly correct 0.5, wrong 0. It is `null` when every score is the same, because it cannot be computed.
