 # Workflow
	
 ## 1.	Split PDFs
Breaks large PDF files into smaller chunks for easier processing.
python step_1_split_pdfs.py

## 2.	Chapter Extraction
Identifies and extracts chapter-level divisions.
python step_2_chapter_extraction.py

## 3.	Find Sections
Within each chapter, detects section boundaries.
python step_3_finding_section.py

## 4.	Refine Sections
Cleans and redefines section structures for consistency.
python step_4_sections_redefined.py

## 5.	Extract Content
Retrieves actual text content from the sections.
python step_5_content_extraction.py

## 6.	Orchestrated Run
Run the full pipeline in sequence:
python supermain.py
