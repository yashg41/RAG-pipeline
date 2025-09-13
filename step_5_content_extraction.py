import os
import sys
import json
import argparse
import tempfile
import time
import re
from typing import List, Dict, Optional, Tuple

# --- This section allows the script to find local modules ---
# Ensure files like llm_ask.py, schema.py, and logger.py are in the same directory.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
# --- End of local module fix ---

# --- Assumed Local Imports ---
# These files must exist for the script to run.
# schema.py: Contains Pydantic models like ContentExtractionResponse, ContentExtraction.
# llm_ask.py: Contains your LLMClient for making API calls.
# logger.py: Contains your pre-configured logger instance.
from llm_ask import LLMClient
from schema import ContentExtractionResponse, ContentExtraction
from logger import logger, define_log_level
# --- End of Assumed Imports ---

from dotenv import load_dotenv
from tqdm import tqdm
from PIL import Image, ImageDraw, ImageFont
from concurrent.futures import ThreadPoolExecutor, as_completed

load_dotenv()

#region Helper Functions

def _clean_name(name: str) -> str:
    """
    Normalizes a section name for robust comparison.
    - Converts to lowercase.
    - Removes leading/trailing whitespace and common numbering/punctuation.
    - Collapses multiple spaces into one.
    """
    if not isinstance(name, str):
        return ""
    name = name.lower().strip()
    # Remove numbering like 1., 1.1, (a), etc. at the start of the string
    name = re.sub(r'^\s*[\d\.\(\)a-z]+\s*[\.\):-]?\s*', '', name)
    # Remove all non-alphanumeric characters (except spaces)
    name = re.sub(r'[^\w\s]', '', name)
    # Collapse multiple whitespace characters into a single space
    name = re.sub(r'\s+', ' ', name).strip()
    return name

def add_page_number_to_image(image_path: str, page_number: int) -> str:
    """Add page number overlay to an image and return the path to the temporary file."""
    try:
        img = Image.open(image_path)
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("arial.ttf", 40)
        except IOError:
            font = ImageFont.load_default()
        
        text = f"Page {page_number}"
        bbox = draw.textbbox((0, 0), text, font=font)
        text_width, text_height = bbox[2] - bbox[0], bbox[3] - bbox[1]
        
        margin, padding = 20, 10
        x = img.width - text_width - margin
        y = margin
        
        rect_coords = [x - padding, y - padding, x + text_width + padding, y + text_height + padding]
        draw.rectangle(rect_coords, fill='white', outline='black', width=2)
        draw.text((x, y), text, fill='black', font=font)
        
        with tempfile.NamedTemporaryFile(delete=False, suffix='.png', mode='wb') as temp_file:
            img.save(temp_file, format='PNG')
            return temp_file.name
    except Exception as e:
        logger.error(f"Error adding page number to image {image_path}: {e}")
        return image_path

def load_json_file(file_path: str) -> Optional[Dict]:
    """Load data from a JSON file."""
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        logger.error(f"Failed to load or parse JSON file at {file_path}: {e}")
        return None

def load_prompt_template(prompt_path: str) -> Optional[str]:
    """Load the system prompt from a markdown file."""
    try:
        with open(prompt_path, 'r', encoding='utf-8') as f:
            return f.read()
    except FileNotFoundError:
        logger.error(f"Prompt template file not found at: {prompt_path}")
        return None

def find_image_for_page(images_folder: str, page_num: int) -> Optional[str]:
    """Finds the image file for a given page number, trying common formats."""
    for ext in ['.jpg', '.jpeg', '.png']:
        for name_format in [f"page_{page_num:04d}", f"page_{page_num}"]:
            path = os.path.join(images_folder, f"{name_format}{ext}")
            if os.path.exists(path):
                return path
    return None

def format_extraction_plan_for_prompt(section_plan: Dict) -> str:
    """Formats the extraction plan into a readable string for the prompt."""
    return json.dumps(section_plan, indent=2)

#endregion

#region Core Logic

def process_single_section(section_info: Dict, images_folder: str, llm_client: LLMClient, system_prompt_template: str, doc_name: str, model_name: Optional[str] = None) -> Tuple[Dict, int, int, Optional[str]]:
    """
    Processes a single top-level section from the plan. It handles batching for large sections
    and orchestrates the extraction and merging of a flat list of content results.
    Returns the result object, token counts, and model name used.
    """
    batches = create_batches_for_section(section=section_info)
    if not batches:
        logger.warning(f"No batches created for section '{section_info.get('section')}'. Returning failed item.")
        output_item = section_info.copy()
        output_item.pop("subsections", None)  # MODIFICATION: Remove redundant subsections field
        output_item["extraction_plan"] = section_info
        output_item["extraction_result"] = None
        return output_item, 0, 0, None

    section_batch_results = []
    total_input_tokens, total_output_tokens = 0, 0
    model_used = None
    intra_section_context = ""  # Context for sub-batches within the same section

    for batch in batches:
        context_for_llm = f"CONTEXT FROM PREVIOUS BATCH OF THIS SECTION:\n{intra_section_context}" if intra_section_context else "No prior context for this section is available."

        extractions_list, batch_input, batch_output, batch_model_used = extract_content_for_batch(batch, images_folder, llm_client, system_prompt_template, doc_name, context_for_llm, model_name)
        if batch_model_used:
            model_used = batch_model_used
        total_input_tokens += batch_input
        total_output_tokens += batch_output

        if extractions_list:
            section_batch_results.append(extractions_list)
            # Update context for the next batch based on the LAST item in the returned list
            last_extraction = extractions_list[-1]
            content_preview = (last_extraction.content or "").strip().replace('\n', ' ')[:200]
            intra_section_context = f"The last processed batch for this section ended with: \"{content_preview}...\""
        else:
            logger.error(f"Batch failed for section '{section_info['section']}'. Aborting subsequent batches for this section.")
            break
    
    # Flatten the list of lists (from each batch) into a single flat list of extractions
    all_extractions_flat = [extraction for batch_list in section_batch_results for extraction in batch_list]
    
    # Merge the content of sections that were split across batches
    merged_extractions = merge_sub_batch_results(all_extractions_flat)
    
    # Format the final output object for this top-level section
    output_item = section_info.copy()
    output_item.pop("subsections", None)  # MODIFICATION: Remove redundant subsections field
    output_item["extraction_plan"] = section_info
    output_item["extraction_result"] = [item.model_dump() for item in merged_extractions] if merged_extractions else None
    return output_item, total_input_tokens, total_output_tokens, model_used


def create_batches_for_section(section: Dict, max_pages_per_batch: int = 25) -> List[Dict]:
    """Creates batches for a single section, splitting if it's too large."""
    start_page, end_page = section.get('start_page', 1), section.get('end_page', 1)
    full_page_range = list(range(start_page, end_page + 1))
    
    if not full_page_range:
        logger.warning(f"Section '{section['section']}' has an invalid page range. Skipping.")
        return []

    if len(full_page_range) <= max_pages_per_batch:
        return [{'section_info': section, 'page_range': full_page_range, 'is_sub_batch': False}]
    
    logger.info(f"Section '{section['section']}' is large ({len(full_page_range)} pages). Splitting into batches.")
    sub_batches = []
    total_sub_batches = (len(full_page_range) + max_pages_per_batch - 1) // max_pages_per_batch
    for i in range(0, len(full_page_range), max_pages_per_batch):
        chunk_pages = full_page_range[i:i + max_pages_per_batch]
        sub_batches.append({
            'section_info': section, 'page_range': chunk_pages, 'is_sub_batch': True,
            'sub_batch_index': (i // max_pages_per_batch) + 1, 'total_sub_batches': total_sub_batches
        })
    return sub_batches

def merge_sub_batch_results(results: List[ContentExtraction]) -> Optional[List[ContentExtraction]]:
    """
    Intelligently merges a flat list of content extractions from multiple sub-batches.
    If two adjacent extractions in the list have the same cleaned section name, their
    content, tables, and images are merged. This handles sections split across pages/batches.
    """
    if not results:
        return None
    
    # Start with the first extraction as the initial item in our merged list
    merged_sections: List[ContentExtraction] = [results[0].model_copy(deep=True)]

    # Iterate through the rest of the extractions
    for i in range(1, len(results)):
        current_extraction = results[i]
        last_merged_extraction = merged_sections[-1]

        # Normalize names for robust comparison
        current_name_cleaned = _clean_name(current_extraction.section)
        last_name_cleaned = _clean_name(last_merged_extraction.section)

        # If the current section is a continuation of the previous one
        if current_name_cleaned and current_name_cleaned == last_name_cleaned:
            # Merge content
            if current_extraction.content:
                last_merged_extraction.content += f"\n{current_extraction.content}"
            # Merge tables
            if current_extraction.tables:
                if last_merged_extraction.tables is None:
                    last_merged_extraction.tables = []
                last_merged_extraction.tables.extend(current_extraction.tables)
            # Merge images
            if current_extraction.images:
                if last_merged_extraction.images is None:
                    last_merged_extraction.images = []
                last_merged_extraction.images.extend(current_extraction.images)
        else:
            # It's a new, distinct section, so add it to our list
            merged_sections.append(current_extraction.model_copy(deep=True))
            
    logger.info(f"Processed {len(results)} raw extractions, merged into {len(merged_sections)} unique sections.")
    return merged_sections

def extract_content_for_batch(batch: Dict, images_folder: str, llm_client: LLMClient, system_prompt_template: str, doc_name: str, context: str, model_name: Optional[str] = None) -> Tuple[Optional[List[ContentExtraction]], int, int, Optional[str]]:
    """Makes a single API call to extract content for a given batch. Returns a list of sections found, token counts, and model name."""
    image_paths_with_pages, temp_files = [], []
    
    for page_num in batch['page_range']:
        original_path = find_image_for_page(images_folder, page_num)
        if original_path:
            annotated_path = add_page_number_to_image(original_path, page_num)
            image_paths_with_pages.append(annotated_path)
            if annotated_path != original_path: temp_files.append(annotated_path)
        else:
            logger.warning(f"Image not found for page {page_num} in folder {images_folder}")

    if not image_paths_with_pages:
        logger.error(f"No images for batch of section '{batch['section_info']['section']}'.")
        return None, 0, 0, None

    section_info = batch['section_info']
    section_details_json = format_extraction_plan_for_prompt(section_info)
    
    system_prompt = system_prompt_template.format(
        document_name=doc_name,
        extraction_plan_for_section=section_details_json,
        page_numbers=', '.join(map(str, batch['page_range'])),
        context=context or "This is the first batch. There is no prior context."
    )

    query = f"Extract the content for the section \"{section_info['section']}\" and its subsections as defined in the extraction plan, using the provided page images."
    if batch.get('is_sub_batch'):
        query += f"\n\nIMPORTANT: This is sub-batch {batch['sub_batch_index']} of {batch['total_sub_batches']}. Focus ONLY on content within the provided pages. Use the context to ensure seamless continuation from the previous batch."

    response_content, max_retries, input_tokens, output_tokens, model_used = None, 3, 0, 0, None
    try:
        for attempt in range(max_retries):
            try:
                result = llm_client.ask(query=query, system_prompt=system_prompt, image_paths=image_paths_with_pages, json_mode=True, pydantic_model=ContentExtractionResponse, model_name=model_name)
                
                input_tokens = result.get("input_tokens", 0)
                output_tokens = result.get("output_tokens", 0)
                model_used = result.get("model_name")

                response_wrapper = result.get('content') # This is a ContentExtractionResponse object
                if response_wrapper and response_wrapper.extracted_sections:
                    # The LLM returns a flat list of sections found in the pages.
                    response_content = response_wrapper.extracted_sections
                    logger.info(f"Successfully extracted {len(response_content)} sections from batch for top-level section '{section_info['section']}'")
                else:
                    logger.error(f"LLM returned no valid content or empty list for: {section_info['section']}")
                    response_content = None # Ensure it's None on failure
                break
            except Exception as e:
                logger.warning(f"LLM call failed for '{section_info['section']}' (Attempt {attempt + 1}/{max_retries}). Error: {e}")
                if attempt + 1 >= max_retries: raise
                time.sleep(2 ** (attempt + 1))
    except Exception as e:
        logger.error(f"LLM call failed permanently for section '{section_info['section']}': {e}", exc_info=True)
    finally:
        for path in temp_files:
            try:
                os.unlink(path)
            except OSError as e:
                logger.warning(f"Could not delete temp file {path}: {e}")
    return response_content, input_tokens, output_tokens, model_used

#endregion

#region Main Orchestrator

def process_document(json_path: str, prompt_template: str, images_root: str, output_dir: str, model_name: Optional[str] = None) -> bool:
    """Main function to process a document end-to-end using concurrency."""
    mapping_data = load_json_file(json_path)
    if not mapping_data or "document_name" not in mapping_data: return False

    doc_name = mapping_data["document_name"]
    output_filename = os.path.join(output_dir, f"{doc_name}_content.json")
    os.makedirs(output_dir, exist_ok=True)

    images_folder = os.path.join(images_root, doc_name)
    if not os.path.isdir(images_folder):
        logger.error(f"Images folder not found: {images_folder}"); return False

    all_sections_in_plan = [s for s in mapping_data.get("extraction_plan", []) if s.get("extract_content", False)]
    if not all_sections_in_plan:
        logger.warning(f"No sections marked for extraction in {doc_name}."); return True

    llm_client = LLMClient(provider="openai")
    final_results, processed_sections_keys = [], set()
    total_input_tokens, total_output_tokens = 0, 0
    model_used = None
    has_failures = False

    # --- Consolidated Resume Logic ---
    if os.path.exists(output_filename):
        try:
            with open(output_filename, 'r', encoding='utf-8') as f:
                existing_data = json.load(f)
            # Keep only the successful results from the previous run as the base
            final_results = [item for item in existing_data.get("results", []) if item.get("extraction_result")]
            # Load existing token counts
            total_input_tokens = existing_data.get("total_input_tokens", 0)
            total_output_tokens = existing_data.get("total_output_tokens", 0)
            model_used = existing_data.get("model_name")
            # Identify the keys of successfully processed top-level sections
            processed_sections_keys = {(item.get('section'), item.get('start_page')) for item in final_results}
            if processed_sections_keys:
                logger.info(f"Resuming job. Found {len(processed_sections_keys)} successfully processed sections. Tokens: {total_input_tokens} in, {total_output_tokens} out. Model: {model_used}")
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            logger.warning(f"Could not parse resume file {output_filename}. Starting fresh. Error: {e}")
            final_results, processed_sections_keys = [], set()
            total_input_tokens, total_output_tokens, model_used = 0, 0, None

    # Filter out top-level sections that were already successfully processed.
    sections_to_process = [s for s in all_sections_in_plan if (s.get('section'), s.get('start_page')) not in processed_sections_keys]

    if not sections_to_process:
        logger.success(f"All sections for '{doc_name}' were already successfully processed.")
        return True

    logger.info(f"Starting concurrent content extraction for {len(sections_to_process)} sections in '{doc_name}'.")

    with ThreadPoolExecutor(max_workers=10) as executor:
        future_to_section = {
            executor.submit(process_single_section, section_info, images_folder, llm_client, prompt_template, doc_name, model_name): section_info
            for section_info in sections_to_process
        }

        progress_bar = tqdm(as_completed(future_to_section), total=len(sections_to_process), desc=f"Processing Sections for {doc_name}")
        for future in progress_bar:
            section_info = future_to_section[future]
            try:
                output_item, section_input, section_output, section_model_used = future.result()
                final_results.append(output_item)
                total_input_tokens += section_input
                total_output_tokens += section_output
                if section_model_used:
                    model_used = section_model_used

                if output_item.get("extraction_result") is None:
                    has_failures = True
                    logger.warning(f"Extraction failed or produced no content for section '{section_info.get('section')}'.")
                else:
                    logger.info(f"Successfully processed section '{section_info.get('section')}'.")

            except Exception as exc:
                has_failures = True
                logger.error(f"Section '{section_info.get('section')}' generated an exception: {exc}", exc_info=True)
                # Record the failure
                failed_item = section_info.copy()
                failed_item.pop("subsections", None) # MODIFICATION: Remove redundant subsections field
                failed_item["extraction_plan"] = section_info
                failed_item["extraction_result"] = None
                failed_item["error"] = str(exc)
                final_results.append(failed_item)
            
            # Incremental Save - overwrites the file with the latest complete list
            final_results.sort(key=lambda x: x.get('start_page', 0))
            output_data = {
                "document_name": doc_name,
                "total_input_tokens": total_input_tokens,
                "total_output_tokens": total_output_tokens,
                "model_name": model_used,
                "results": final_results
            }
            with open(output_filename, 'w', encoding='utf-8') as f:
                json.dump(output_data, f, indent=4, ensure_ascii=False)
            logger.debug(f"Incremental save complete after processing '{section_info.get('section')}'.")

    logger.info(f"Total tokens used for {doc_name}: {total_input_tokens} input, {total_output_tokens} output. Model: {model_used}")
    if has_failures:
        logger.error(f"Extraction FAILED for one or more sections. Output may be incomplete.")
        return False
    
    logger.success(f"Extraction complete for '{doc_name}'. Output saved to: {output_filename}")
    return True

#endregion

#region Entry Point

def main():
    parser = argparse.ArgumentParser(description="Extract content from a document based on a JSON extraction plan.")
    parser.add_argument("json_path", type=str, help="Path to the input JSON file with the extraction plan.")
    parser.add_argument("--images-root", type=str, default="images_per_doc", help="Root folder containing document-specific image subfolders.")
    parser.add_argument("--log-file", type=str, default=None, help="Optional: Name of the log file to write to.")
    args = parser.parse_args()
    
    define_log_level(name="content_extractor", log_filename=args.log_file)
    
    output_dir = "extracted_content"
    prompt_path = "content_prompt.md"
    model_name = os.getenv("CONTENT_EXTRACTION_MODEL")

    if not os.path.isfile(args.json_path):
        logger.error(f"Input JSON file not found: {args.json_path}"); sys.exit(1)
        
    prompt_template = load_prompt_template(prompt_path)
    if not prompt_template: sys.exit(1)
        
    if not process_document(args.json_path, prompt_template, args.images_root, output_dir, model_name):
        sys.exit(1)

if __name__ == "__main__":
    main()

#endregion