import os
import sys

# --- FIX: Ensure local modules can be imported ---
# This block adds the project's root directory to Python's search path.
# It guarantees that modules like llm_ask, schema, and logger can be found
# when this script is called as a subprocess.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
# --- END FIX ---

import json
import time
import argparse
import tempfile
from typing import List, Dict

from llm_ask import LLMClient
from schema import ChapterMappingResponse
from logger import logger, define_log_level

from dotenv import load_dotenv
from tqdm import tqdm
from PIL import Image, ImageDraw, ImageFont

load_dotenv()


def add_page_number_to_image(image_path, page_number):
    """Overlay page number on an image for clarity."""
    try:
        img = Image.open(image_path)
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("arial.ttf", 40)
        except IOError:
            font = ImageFont.load_default()

        margin = 20
        padding = 10
        text = f"Page {page_number}"
        bbox = draw.textbbox((0, 0), text, font=font)
        text_width = bbox[2] - bbox[0]
        text_height = bbox[3] - bbox[1]
        x = img.width - text_width - margin - padding
        y = margin
        rect_x1, rect_y1, rect_x2, rect_y2 = x - padding, y - padding, x + text_width + padding, y + text_height + padding
        draw.rectangle([rect_x1, rect_y1, rect_x2, rect_y2], fill="white", outline="black", width=2)
        draw.text((x, y), text, fill="black", font=font)

        with tempfile.NamedTemporaryFile(delete=False, suffix=".png", mode='wb') as temp_file:
            img.save(temp_file, format='PNG')
            return temp_file.name
    except Exception as e:
        logger.error(f"Error annotating image {image_path}: {e}")
        return image_path


def cleanup_temp_images(temp_paths: List[str]):
    """Clean up temporary image files"""
    for p in temp_paths:
        if p and os.path.exists(p):
            try:
                os.unlink(p)
            except Exception as e:
                logger.warning(f"Could not delete temp file {p}: {e}")


def build_context(chapters: List[Dict]) -> str:
    """Build context string from previously detected chapters"""
    if not chapters:
        return ""
    lines = ["Known chapters so far:"]
    for ch in chapters:
        end = ch.get('end_page') or "Not yet determined"
        lines.append(f"- {ch['chapter']} (pages {ch['start_page']}-{end})")
    
    lines.append("\nIMPORTANT:")
    lines.append("- If a chapter is continuing and its end page is not in this batch, return null for the end page.")
    lines.append("- Only set end_page if you are certain of the chapter's end.")
    return "\n".join(lines)


# --- FIX START: Added 'is_final_run' parameter to the function signature ---
def post_process_chapters(chapters: List[Dict], total_pages: int, is_final_run: bool = False) -> List[Dict]:
# --- FIX END ---
    """Sorts, cleans, and fills gaps in a list of chapters."""
    if not chapters:
        return []
    
    # Sort by start page first to handle logic correctly
    chapters.sort(key=lambda c: c['start_page'])

    # --- NEW GUARDRAIL: Check for a gap at the beginning ---
    first_chapter = chapters[0]
    if first_chapter.get('start_page', 1) > 1:
        logger.warning(f"No chapter found starting on page 1. Creating a default 'Front Matter' chapter for pages 1-{first_chapter['start_page'] - 1}.")
        front_matter = {
            "chapter": "Front Matter",
            "start_page": 1,
            "end_page": first_chapter['start_page'] - 1
        }
        chapters.insert(0, front_matter) # Insert at the beginning

    # De-duplicate chapters where the name is the same, merging them
    cleaned = []
    for ch in chapters:
        if not cleaned:
            cleaned.append(ch)
            continue
        prev = cleaned[-1]
        # Use a simplified name for robust comparison
        if ch['chapter'].strip().lower() == prev['chapter'].strip().lower():
            # Merge by taking the max end_page, handling None cases
            prev['end_page'] = max(filter(None, [prev.get('end_page'), ch.get('end_page')]), default=None)
            continue
        cleaned.append(ch)
    chapters = cleaned
    
    # Fill gaps between chapters by extending the previous chapter
    for i in range(len(chapters) - 1):
        current_chapter = chapters[i]
        next_chapter = chapters[i + 1]
        
        # If end page is missing or there's a gap, fill it
        if current_chapter.get('end_page') is None or current_chapter['end_page'] < next_chapter['start_page'] - 1:
            new_end_page = next_chapter['start_page'] - 1
            logger.info(f"Filling gap by extending chapter '{current_chapter['chapter']}' to page {new_end_page}.")
            current_chapter['end_page'] = new_end_page

    # --- FIX START: This block now only runs on the final call, after all batches are processed ---
    # Ensure the very last chapter extends to the end of the document
    if is_final_run and chapters:
        last_chapter = chapters[-1]
        if last_chapter.get('end_page') is None or last_chapter['end_page'] < total_pages:
            logger.info(f"Extending final chapter '{last_chapter['chapter']}' to cover all pages (end at {total_pages}).")
            last_chapter['end_page'] = total_pages
    # --- FIX END ---
        
    return chapters

def load_prompt_template(prompt_path: str) -> str:
    """Loads the prompt template from a file."""
    try:
        with open(prompt_path, 'r', encoding='utf-8') as f:
            return f.read()
    except FileNotFoundError:
        logger.error(f"Prompt file not found at: {prompt_path}")
        raise

def detect_chapters_for_document(images_folder: str, doc_name: str, llm_client: LLMClient, output_dir: str, batch_size: int, prompt_template: str, model_name: str = None) -> str:
    """Core chapter detection function with incremental saving and resuming."""
    output_file = os.path.join(output_dir, f"{doc_name}_chapters.json")
    image_files = sorted([f for f in os.listdir(images_folder) if f.lower().endswith((".png", ".jpg", ".jpeg"))],
                         key=lambda n: int("".join(filter(str.isdigit, os.path.splitext(n)[0])) or 0))

    if not image_files:
        logger.warning(f"No images found in {images_folder}. Skipping chapter detection.")
        return ""

    total_pages = len(image_files)
    chapters = []
    start_index = 0
    total_input_tokens = 0
    total_output_tokens = 0
    model_used = None
    
    if os.path.exists(output_file):
        try:
            with open(output_file, "r") as f:
                data = json.load(f)
                chapters = data.get("chapters", [])
                total_input_tokens = data.get("total_input_tokens", 0)
                total_output_tokens = data.get("total_output_tokens", 0)
                model_used = data.get("model_name")
                if chapters:
                    # Resume from the start of the last processed chapter to allow for overlap correction
                    last_page_processed = max(c.get('start_page', 0) for c in chapters)
                    start_index = min(last_page_processed - 1, total_pages)
                    logger.info(f"Loaded {len(chapters)} chapters. Resuming from page {start_index + 1}.")
                    logger.info(f"Resuming with {total_input_tokens} input tokens and {total_output_tokens} output tokens.")
        except (json.JSONDecodeError, KeyError) as e:
            logger.warning(f"Could not parse {output_file}, starting from scratch. Error: {e}")
            chapters, start_index, total_input_tokens, total_output_tokens, model_used = [], 0, 0, 0, None

    def get_page_num(fname: str) -> int:
        return int("".join(filter(str.isdigit, os.path.splitext(fname)[0])) or 0)

    progress_bar = tqdm(range(start_index, total_pages, batch_size), desc=f"Detecting chapters for {doc_name}")
    for i in progress_bar:
        batch_files = image_files[i:i + batch_size]
        if not batch_files: continue
            
        original_paths = [os.path.join(images_folder, f) for f in batch_files]
        page_nums = [get_page_num(f) for f in batch_files]
        start_page, end_page = page_nums[0], page_nums[-1]
        
        context_str = build_context(chapters)
        
        if not context_str:
            context_str = (
                "\nThis is the first batch. Identify all chapters that begin in these pages. "
                "Start from the very first page. If there is no clear chapter title on page 1, "
                "use a suitable name like `Front Matter`."
            )
        
        system_prompt = prompt_template.format(
            DYNAMIC_PAGE_RANGE=f"{start_page}-{end_page}",
            DYNAMIC_CONTEXT=context_str
        )
        
        query = f"""Analyze pages {start_page}-{end_page} and identify ONLY major chapter boundaries based on the system guidelines.
                The chapters must be disjoint; one chapter's end page cannot be the start page of the next.
                Ignore minor subsections, numbered paragraphs, and detailed sub-headings."""

        retries = 0
        batch_chapters = []
        max_retries=3
        while retries < max_retries:
            annotated_paths = [add_page_number_to_image(p, n) for p, n in zip(original_paths, page_nums)]
            try:
                result = llm_client.ask(
                    query=query, system_prompt=system_prompt, image_paths=annotated_paths,
                    json_mode=True, pydantic_model=ChapterMappingResponse,
                    model_name=model_name
                )
                
                total_input_tokens += result.get("input_tokens", 0)
                total_output_tokens += result.get("output_tokens", 0)
                model_used = result.get("model_name")

                batch_chapters = [ch.model_dump() for ch in result["content"].chapters]
                break
            except Exception as e:
                retries += 1
                logger.warning(f"Retry {retries}/{max_retries} for batch starting at page {start_page}: {e}")
                if retries >= max_retries:
                    logger.error(f"Failed to process pages {start_page}-{end_page} for {doc_name}")
            finally:
                cleanup_temp_images(annotated_paths)

        if batch_chapters:
            chapters.extend(batch_chapters)
            # --- FIX START: Call post-processing incrementally with is_final_run=False ---
            processed_chapters = post_process_chapters(chapters, total_pages, is_final_run=False)
            # --- FIX END ---
            
            output = {
                "document_name": doc_name,
                "total_pages": total_pages,
                "total_input_tokens": total_input_tokens,
                "total_output_tokens": total_output_tokens,
                "model_name": model_used,
                "chapters": processed_chapters
            }
            with open(output_file, "w") as f:
                json.dump(output, f, indent=4)
            logger.info(f"Progress saved. Processed up to page {end_page}.")
            chapters = processed_chapters

    # --- FINAL GUARDRAIL & SAVE ---
    logger.info("Performing final post-processing and applying guardrails...")
    # --- FIX START: Final call to post-processing with is_final_run=True ---
    final_chapters = post_process_chapters(chapters, total_pages, is_final_run=True)
    # --- FIX END ---

    # --- NEW GUARDRAIL: Handle case where no chapters were found at all ---
    if not final_chapters and total_pages > 0:
        logger.warning("Could not detect any chapters. Creating a single default chapter for the entire document.")
        final_chapters = [{
            "chapter": "Full Document",
            "start_page": 1,
            "end_page": total_pages
        }]

    final_output = {
        "document_name": doc_name,
        "total_pages": total_pages,
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "model_name": model_used,
        "chapters": final_chapters
    }
    with open(output_file, "w") as f:
        json.dump(final_output, f, indent=4)

    logger.info(f"Final chapter mapping for {doc_name} saved to: {output_file}")
    logger.info(f"Total tokens used for {doc_name}: {total_input_tokens} input, {total_output_tokens} output. Model: {model_used}")
    return output_file


def main():
    """Main entry point for processing a single document's images for chapter extraction."""
    parser = argparse.ArgumentParser(description="Extracts chapter information from a folder of document images.")
    parser.add_argument("images_folder_path", type=str, help="The path to the folder containing the document's images.")
    parser.add_argument("-o", "--output", default="chapter_mappings", help="The root directory to save the output JSON file.")
    parser.add_argument("--log-file", type=str, default=None, help="Specify a dedicated log file for this run.")
    parser.add_argument("--prompt-file", type=str, default="chapter_prompt.md", help="Path to the markdown file containing the prompt template.")
    args = parser.parse_args()

    if args.log_file:
        define_log_level(name="step_2_chapter_extraction", log_filename=args.log_file)
    
    os.makedirs(args.output, exist_ok=True)

    doc_name = os.path.basename(os.path.normpath(args.images_folder_path))
    logger.info(f"--- Starting Step 2: Chapter Extraction for document: {doc_name} ---")

    try:
        prompt_template = load_prompt_template(args.prompt_file)
        
        llm_client = LLMClient(provider="openai")
        batch_size = int(os.getenv("BATCH_SIZE", "15"))
        model_name = os.getenv("CHAPTER_EXTRACTION_MODEL")
        
        detect_chapters_for_document(
            images_folder=args.images_folder_path,
            doc_name=doc_name,
            llm_client=llm_client,
            output_dir=args.output,
            batch_size=batch_size,
            prompt_template=prompt_template,
            model_name=model_name
        )
        logger.success(f"Successfully completed chapter extraction for {doc_name}")

    except Exception as e:
        logger.exception(f"A critical error occurred during chapter extraction for {doc_name}: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()