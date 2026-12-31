# made_up_library

Builds a folder that looks like the files of a small office and home, all made up, for trying
the app's screens and for pictures in its guide. Not used by the app.

Windows PowerShell, from the project folder:

    .\backend\.venv\Scripts\python.exe -m tools.made_up_library $env:TEMP\made-up --files 150 --seed 1

Linux and macOS:

    backend/.venv/bin/python -m tools.made_up_library /tmp/made-up --files 150 --seed 1

The folder must be new or empty and outside the project. Nothing is removed or overwritten.

**What is made, and why**

- Letters, invoices with tax, tender notices with closing dates, licences and contracts with
  "Valid until" dates, meeting notes and lists (Word, Excel, PDF, CSV, text): for search,
  sorting and expiry dates.
- About one file in five in Urdu, some in both languages.
- Exact copies and a second version of a contract: for duplicates.
- A messy `Downloads` folder, names such as `scan0001`, an empty file and a very long name.
- Scans and photos drawn by the program: for reading pictures.
- A bank statement, a medical report and the like: these should count as private. Their numbers
  are put together when the tool runs and start with zeros.

Beside the folder, not in it, `<folder>.list.json` names every file with its kind, language,
date, what it is a copy or version of, whether it should count as private, and its SHA-256.
Compare what the app found with it. The same seed gives the same files.

**Limits:** PDFs hold Latin letters only, so Urdu text is in Word and text files. Scans are
English only.
