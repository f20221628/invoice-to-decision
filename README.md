# Invoice to decision

Pick a sample invoice and see the decision (APPROVE, REVIEW, HOLD or REJECT) with every check.

- Fields were read from each PDF in advance: 8 by Gemini and 15 by Claude. The screen says which.
- The decision is made live by plain Python rules in `rules.py`.
- All data is fictional.
