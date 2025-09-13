import os
import sys
import subprocess
from concurrent.futures import ProcessPoolExecutor, as_completed
from logger import logger, define_log_level
import time

# --- Configuration ---
PDF_SOURCE_DIRECTORY = "test_pdfs"

# --- NEW: Set the maximum number of concurrent processes ---
# This will ensure a maximum of 10 PDFs are processed at any given time.
MAX_WORKERS = 15

def run_main_for_pdf(pdf_path: str) -> tuple[str, bool, str, float]:
    """
    Worker function that calls main.py for a single PDF file.
    This function is executed in a separate process by the ProcessPoolExecutor.
    """
    # --- MODIFICATION: Log the start of processing for this specific file ---
    # This message will appear as soon as a worker picks up this job.
    filename = os.path.basename(pdf_path)
    logger.info(f"--> Starting processing for: {filename}")
    
    start_time = time.time()
    main_script_path = os.path.join(os.path.dirname(__file__), 'main.py')
    command = [sys.executable, main_script_path, pdf_path]
    
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, check=True, encoding='utf-8'
        )
        combined_output = result.stdout + result.stderr
        duration = time.time() - start_time
        return (pdf_path, True, combined_output, duration)
    except subprocess.CalledProcessError as e:
        combined_output = e.stdout + e.stderr
        duration = time.time() - start_time
        return (pdf_path, False, combined_output, duration)

def main():
    """
    Finds all PDFs, sorts them by size, and processes them with a concurrency limit.
    """
    define_log_level(name="supermain")
    logger.info("--- Starting Super Main ---")

    try:
        pdf_files = [
            os.path.join(PDF_SOURCE_DIRECTORY, f)
            for f in os.listdir(PDF_SOURCE_DIRECTORY)
            if f.lower().endswith(".pdf")
        ]
    except FileNotFoundError:
        logger.error(f"Source directory not found: '{PDF_SOURCE_DIRECTORY}'")
        return

    if not pdf_files:
        logger.warning(f"No PDF files found in '{PDF_SOURCE_DIRECTORY}'. Exiting.")
        return

    # Sort the list of PDF files by size (smallest first)
    total_files = len(pdf_files)
    logger.info(f"Found {total_files} PDF(s). Sorting them by size...")
    try:
        pdf_files.sort(key=lambda p: os.path.getsize(p))
    except FileNotFoundError as e:
        logger.error(f"An error occurred during sorting. A file may have been deleted: {e}")
        return

    logger.info(f"Starting parallel execution with a concurrency limit of {MAX_WORKERS} jobs...")

    processed_count = 0
    # The ProcessPoolExecutor will manage the concurrency limit automatically.
    with ProcessPoolExecutor(max_workers=MAX_WORKERS) as executor:
        # Submit all jobs to the pool at once. The executor will queue them.
        futures = {executor.submit(run_main_for_pdf, pdf): pdf for pdf in pdf_files}

        # Process results as they are completed.
        for future in as_completed(futures):
            processed_count += 1
            pdf_path, success, output, duration = future.result()
            filename = os.path.basename(pdf_path)
            
            # --- MODIFICATION: Add a progress counter and duration to the output ---
            progress_prefix = f"({processed_count}/{total_files})"
            duration_str = f"in {duration:.2f}s"

            if success:
                logger.success(f"{progress_prefix} FINISHED: {filename} {duration_str}")
            else:
                logger.error(f"{progress_prefix} FAILED: {filename} {duration_str}")
                logger.error(f"--- Error details for {filename} ---\n{output.strip()}")

    logger.info("--- Super Main has finished all tasks. ---")


if __name__ == "__main__":
    main()