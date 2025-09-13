import subprocess
import os
import sys
import argparse

# Import the custom logger and the define_log_level function
from logger import logger, define_log_level

def main():
    """
    Main controller to run the PDF processing pipeline:
    1. Split PDF into images.
    2. Extract chapters from the images.a
    3. Find sections within the chapters.
    4. Redefine/process the extracted sections.
    5. Extract content based on redefined sections.
    """
    # --- Argument Parsing ---
    parser = argparse.ArgumentParser(description="A wrapper script to call the PDF processing pipeline.")
    parser.add_argument("pdf_path", type=str, help="Relative or absolute path to the PDF file to process.")
    args = parser.parse_args()

    pdf_file_path = args.pdf_path
    
    # --- ENHANCED LOGGING & PATH SETUP ---
    pdf_basename = os.path.basename(pdf_file_path)
    pdf_filename_no_ext = os.path.splitext(pdf_basename)[0]
    log_filename = f"{pdf_filename_no_ext}.log"
    
    # Predictable output paths for each step
    images_output_root = "images_per_doc"
    chapters_output_root = "chapter_mappings"
    sections_output_root = "section_mappings"
    resolved_sections_output_root = "resolved_section_mappings" # Added for Step 5 input
    
    images_folder_path = os.path.join(images_output_root, pdf_filename_no_ext)
    
    chapter_json_filename = f"{pdf_filename_no_ext}_chapters.json"
    chapter_json_path = os.path.join(chapters_output_root, chapter_json_filename)

    sections_json_filename = f"{pdf_filename_no_ext}_sections.json"
    sections_json_path = os.path.join(sections_output_root, sections_json_filename)
    
    # Define the input path for Step 5, which is the expected output from Step 4
    resolved_sections_json_path = os.path.join(resolved_sections_output_root, sections_json_filename)

    # Re-initialize the logger to use the specific, shared log file
    # Note: Assumes logger is configured to write to a 'logs' subdirectory.
    define_log_level(name="main_controller", log_filename=log_filename)
    
    logger.info(f"--- Starting pipeline in main.py for target: {pdf_file_path} ---")
    logger.info(f"All logs for this run will be in: logs/{log_filename}")

    # --- Configuration of Scripts ---
    script_dir = os.path.dirname(os.path.abspath(__file__))
    script_step1 = os.path.join(script_dir, 'step_1_split_pdfs.py')
    script_step2 = os.path.join(script_dir, 'step_2_chapter_extraction.py')
    script_step3 = os.path.join(script_dir, 'step_3_finding_section.py')
    script_step4 = os.path.join(script_dir, 'step_4_sections_redefined.py')
    script_step5 = os.path.join(script_dir, 'step_5_content_extraction.py') # Added Step 5 script

    # --- Pre-run Checks ---
    if not os.path.isfile(pdf_file_path):
        logger.error(f"Input PDF file not found at path: {pdf_file_path}")
        return
    # Added Step 5 to the check
    for script_path in [script_step1, script_step2, script_step3, script_step4, script_step5]: 
        if not os.path.exists(script_path):
            logger.error(f"Required script not found: {script_path}")
            return
        
    try:
        # --- Step 1: Split PDF to Images ---
        logger.info(f"--- Starting Step 1: Splitting PDF to images ---")
        command_step1 = [sys.executable, script_step1, pdf_file_path, "--log-file", log_filename]
        logger.info(f"Executing command: {' '.join(command_step1)}")
        result_step1 = subprocess.run(command_step1, capture_output=True, text=True, check=True)
        logger.success("--- Step 1 finished successfully. ---")
        if result_step1.stderr:
            logger.info(f"--- Logs from Step 1 ---\n{result_step1.stderr.strip()}")

        # --- Step 2: Extract Chapters from Images ---
        logger.info(f"--- Starting Step 2: Extracting chapters from images ---")
        command_step2 = [sys.executable, script_step2, images_folder_path, "--log-file", log_filename]
        logger.info(f"Executing command: {' '.join(command_step2)}")
        result_step2 = subprocess.run(command_step2, capture_output=True, text=True, check=True)
        logger.success("--- Step 2 finished successfully. ---")
        if result_step2.stderr:
            logger.info(f"--- Logs from Step 2 ---\n{result_step2.stderr.strip()}")

        # --- Step 3: Find Sections from Chapters ---
        logger.info(f"--- Starting Step 3: Finding sections from chapters ---")
        logger.info(f"Passing chapter JSON path to Step 3: {chapter_json_path}")
        
        command_step3 = [
            sys.executable,
            script_step3,
            chapter_json_path,
            images_output_root,
            "--log-file",
            log_filename
        ]
        
        logger.info(f"Executing command: {' '.join(command_step3)}")
        result_step3 = subprocess.run(command_step3, capture_output=True, text=True, check=True)
        logger.success("--- Step 3 finished successfully. ---")
        if result_step3.stderr:
            logger.info(f"--- Logs from Step 3 ---\n{result_step3.stderr.strip()}")

        # --- Step 4: Redefine Sections ---
        logger.info(f"--- Starting Step 4: Redefining sections ---")
        
        if not os.path.isfile(sections_json_path):
            logger.error(f"Input JSON for Step 4 not found. Expected at: {sections_json_path}")
            logger.error("Step 3 may have failed to produce its output. Stopping pipeline.")
            return

        logger.info(f"Passing section JSON path to Step 4: {sections_json_path}")
        command_step4 = [
            sys.executable,
            script_step4,
            sections_json_path,
            "--log-file",
            log_filename
        ]
        logger.info(f"Executing command: {' '.join(command_step4)}")
        result_step4 = subprocess.run(command_step4, capture_output=True, text=True, check=True)
        logger.success("--- Step 4 finished successfully. ---")
        if result_step4.stderr:
            logger.info(f"--- Logs from Step 4 ---\n{result_step4.stderr.strip()}")

        # --- Step 5: Extract Content from Redefined Sections ---
        logger.info(f"--- Starting Step 5: Extracting content from sections ---")

        if not os.path.isfile(resolved_sections_json_path):
            logger.error(f"Input JSON for Step 5 not found. Expected at: {resolved_sections_json_path}")
            logger.error("Step 4 may have failed to produce its output. Stopping pipeline.")
            return
            
        logger.info(f"Passing resolved section JSON path to Step 5: {resolved_sections_json_path}")
        command_step5 = [
            sys.executable,
            script_step5,
            resolved_sections_json_path,
            "--images-root",
            images_output_root,
            "--log-file",
            log_filename
        ]
        logger.info(f"Executing command: {' '.join(command_step5)}")
        result_step5 = subprocess.run(command_step5, capture_output=True, text=True, check=True)
        logger.success("--- Step 5 finished successfully. ---")
        if result_step5.stderr:
            logger.info(f"--- Logs from Step 5 ---\n{result_step5.stderr.strip()}")


    except FileNotFoundError:
        logger.error(f"Could not find the python interpreter '{sys.executable}'. Make sure Python is in your system's PATH.")
        
    except subprocess.CalledProcessError as e:
        logger.error(f"--- A step in the pipeline failed! ---")
        logger.error(f"Return Code: {e.returncode}")
        logger.error(f"Failed command: {' '.join(e.args)}")
        if e.stdout:
            logger.warning(f"--- Subprocess Standard Output ---\n{e.stdout.strip()}")
        if e.stderr:
            logger.error(f"--- Subprocess Standard Error ---\n{e.stderr.strip()}")

    finally:
        logger.info(f"--- Pipeline finished in main.py for target: {pdf_file_path} ---")

if __name__ == "__main__":
    main()