# Sample PDFs

Drop any PDFs you want to test on into this folder. They are gitignored
(see `.gitignore` — only this README is tracked), so feel free to use
real documents from your university.

Suggested test fixtures (free, public-domain):

- A born-digital academic paper (e.g. an arXiv preprint).
- A scanned PDF (e.g. a digitised library book page from archive.org).
- A government PDF form (e.g. an IRS or USCIS form — these always have
  AcroForm widgets and exercise the form pipeline).
- A two-column journal article (e.g. an IEEE or ACM paper).

Once you have a file here, run:

```
python cli.py triage samples/your_file.pdf
python cli.py features samples/your_file.pdf
python cli.py estimate-cost samples/your_file.pdf
```
