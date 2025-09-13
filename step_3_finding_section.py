import os
import sys
import json
import time
import argparse
import tempfile
from typing import List, Dict, Tuple, Optional

# --- FIX: Ensure local modules can be imported ---
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
# --- END FIX ---

from llm_ask import LLMClient
from schema import SectionMappingResponse
from logger import logger, define_log_level

from dotenv import load_dotenv
from tqdm import tqdm
from PIL import Image, ImageDraw, ImageFont

load_dotenv()


# --- HELPER FUNCTIONS (UPGRADED) ---

def add_page_number_to_image(image_path, page_number):
    """Overlay page number on an image for clarity and return temp file path."""
    try:
        img = Image.open(image_path)
        draw = ImageDraw.Draw(img)
        try:
            # Use a common font, fallback to default
            font = ImageFont.truetype("arial.ttf", 40)
        except IOError:
            font = ImageFont.load_default()
        
        margin, padding = 20, 10
        text = f"Page {page_number}"
        
        # Calculate text bounding box
        bbox = draw.textbbox((0, 0), text, font=font)
        text_width, text_height = bbox[2] - bbox[0], bbox[3] - bbox[1]
        
        # Position in top-right corner
        x = img.width - text_width - margin - padding
        y = margin
        
        # Draw background rectangle for visibility
        rect_coords = (x - padding, y - padding, x + text_width + padding, y + text_height + padding)
        draw.rectangle(rect_coords, fill="white", outline="black", width=2)
        draw.text((x, y), text, fill="black", font=font)
        
        # Save to a temporary file
        with tempfile.NamedTemporaryFile(delete=False, suffix=".png", mode='wb') as temp_file:
            img.save(temp_file, format='PNG')
            return temp_file.name
    except Exception as e:
        logger.error(f"Error annotating image {image_path}: {e}")
        return image_path

def cleanup_temp_images(temp_paths: List[str]):
    """Delete temporary annotated image files."""
    for p in temp_paths:
        if p and os.path.exists(p):
            try:
                os.unlink(p)
            except Exception as e:
                logger.warning(f"Could not delete temp file {p}: {e}")

def load_prompt_template(prompt_path: str) -> str:
    """Loads the prompt template from a file."""
    try:
        with open(prompt_path, 'r', encoding='utf-8') as f:
            return f.read()
    except FileNotFoundError:
        logger.error(f"Prompt file not found at: {prompt_path}")
        raise

# --- ADVANCED CONTEXT MANAGEMENT FUNCTIONS ---

def get_last_active_parent_section(all_sections: List[Dict], current_page: int) -> Dict:
    """Find the most recent parent section that could still be active."""
    parent_sections = []
    for section in all_sections:
        if section.get('parent_section') is None: # It's a root section
            start_page = section.get('start_page', 0)
            end_page = section.get('end_page')
            # Check if the section started on or before the current page
            if start_page <= current_page:
                # Active if it has no end page or its end page is very recent
                if end_page is None or end_page >= current_page - 5: # Allow a small gap
                     parent_sections.append(section)
    
    if not parent_sections:
        return None
    
    # Return the one that started most recently
    return max(parent_sections, key=lambda x: x.get('start_page', 0))

def build_parent_hierarchy_context(parent_section: Dict, all_sections: List[Dict]) -> Dict:
    """Recursively build the full hierarchy for a given parent section."""
    if not parent_section:
        return {}
    
    parent_name = parent_section['section']
    
    def find_children_recursive(p_name, level):
        children = []
        for section in all_sections:
            # --- FIX: Add guardrail to prevent infinite recursion if a section is its own parent ---
            if section.get('parent_section') == p_name and section.get('section') != p_name:
                child_info = {
                    'section': section['section'],
                    'start_page': section['start_page'],
                    'end_page': section.get('end_page'),
                    'section_level': section.get('section_level', level + 1),
                    'children': find_children_recursive(section['section'], section.get('section_level', level + 1))
                }
                children.append(child_info)
        children.sort(key=lambda x: x.get('start_page', 0))
        return children

    return {
        'section': parent_section['section'],
        'start_page': parent_section['start_page'],
        'end_page': parent_section.get('end_page'),
        'section_level': parent_section.get('section_level', 1),
        'children': find_children_recursive(parent_name, parent_section.get('section_level', 1))
    }

def format_hierarchy_for_prompt(hierarchy: Dict, indent: int = 0) -> str:
    """Format the hierarchy into a readable string for the LLM prompt."""
    if not hierarchy:
        return ""
    
    lines = []
    indent_str = "  " * indent
    end_info = f"ends p.{hierarchy['end_page']}" if hierarchy.get('end_page') else "ongoing"
    lines.append(f"{indent_str}- L{hierarchy['section_level']}: \"{hierarchy['section']}\" (p.{hierarchy['start_page']}-, {end_info})")
    
    for child in hierarchy.get('children', []):
        lines.append(format_hierarchy_for_prompt(child, indent + 1))
        
    return "\n".join(lines)

def build_context_prompt(all_sections: List[Dict], current_start_page: int) -> str:
    """Builds an intelligent context prompt focusing on the last active parent hierarchy."""
    if not all_sections:
        return "This is the first batch being processed. No prior section context exists."

    last_active_parent = get_last_active_parent_section(all_sections, current_start_page)
    
    if not last_active_parent:
        return "No recently active parent section found. You may be starting a new top-level section."

    parent_hierarchy = build_parent_hierarchy_context(last_active_parent, all_sections)
    
    context_lines = [
        "\n\n--- CONTEXT: ACTIVE SECTION HIERARCHY ---",
        "The following is the most likely active parent section and its known subsections. Sections you find in the current pages might belong under this hierarchy.",
        format_hierarchy_for_prompt(parent_hierarchy),
        "-----------------------------------------"
    ]
    return "\n".join(context_lines)


# --- ADVANCED POST-PROCESSING FUNCTIONS ---

def update_parent_section_ranges(all_sections: List[Dict]):
    """Recursively update parent sections' end pages based on their children's end pages."""
    section_map = {s['section']: s for s in all_sections}
    
    for section in reversed(all_sections): # Go backwards to update children first
        parent_name = section.get('parent_section')
        if parent_name and parent_name in section_map:
            parent_section = section_map[parent_name]
            current_parent_end = parent_section.get('end_page') or parent_section['start_page']
            child_end = section.get('end_page') or section['start_page']
            
            if child_end > current_parent_end:
                parent_section['end_page'] = child_end

def clean_section_mappings(sections: List[Dict]) -> List[Dict]:
    """Deduplicate sections and ensure logical consistency."""
    if not sections:
        return []

    # Use a dictionary to handle duplicates, keeping the one with more info
    unique_sections = {}
    for section in sections:
        key = (section['section'], section['start_page'])
        if key not in unique_sections or section.get('end_page') is not None:
             unique_sections[key] = section
    
    cleaned = list(unique_sections.values())
    
    # Sort by start page, then level, to ensure correct order
    cleaned.sort(key=lambda x: (x.get('start_page', 0), x.get('section_level', 1)))
    return cleaned

def extend_sections_to_fill_gaps(sorted_sections: List[Dict], total_pages: int):
    """
    Finds page gaps between sections and resolves them by extending the preceding section.
    This function modifies the list in place.
    """
    if not sorted_sections or total_pages <= 0:
        return

    # Check for gaps between sections
    for i in range(len(sorted_sections) - 1):
        current_section = sorted_sections[i]
        next_section = sorted_sections[i+1]

        current_end = current_section.get('end_page') or current_section.get('start_page', 0)
        next_start = next_section.get('start_page', 0)

        # If a gap exists between the current section's end and the next one's start
        if next_start > current_end + 1:
            new_end_page = next_start - 1
            logger.warning(
                f"Found gap between '{current_section['section']}' (ending p.{current_end}) and "
                f"'{next_section['section']}' (starting p.{next_start}). "
                f"Extending '{current_section['section']}' to end on page {new_end_page}."
            )
            current_section['end_page'] = new_end_page

    # Check for a final gap between the last section and the end of the document
    last_section = sorted_sections[-1]
    last_end = last_section.get('end_page') or last_section.get('start_page', 0)

    if last_end < total_pages:
        logger.warning(
            f"Extending final section '{last_section['section']}' (ending p.{last_end}) "
            f"to cover the rest of the document (up to p.{total_pages})."
        )
        last_section['end_page'] = total_pages


# --- NEW HELPER FUNCTION FOR SAVING ---

def save_progress(output_file: str, doc_name: str, sections: List[Dict], total_input: int, total_output: int, model_name: Optional[str]):
    """Saves the current progress to the output file after post-processing."""
    # Run intermediate post-processing before every save
    cleaned_sections = clean_section_mappings(sections)
    update_parent_section_ranges(cleaned_sections)
    
    # Create the output structure
    progress_output = {
        "document_name": doc_name,
        "section_mappings": cleaned_sections,
        "total_input_tokens": total_input,
        "total_output_tokens": total_output,
        "model_name": model_name,
    }
    with open(output_file, 'w') as f:
        json.dump(progress_output, f, indent=4)
    
    # Return the cleaned sections to be the new master list
    return cleaned_sections


# --- REFACTORED CORE PROCESSING FUNCTION ---

def process_batch(
    original_paths: List[str],
    page_nums: List[int],
    chapter_name: str,
    context_str: str,
    llm_client: LLMClient,
    prompt_template: str,
    model_name: Optional[str] = None,
) -> Tuple[List[Dict], int, int, Optional[str]]:
    """
    Processes a SINGLE BATCH of pages to find sections. This is a single LLM call.
    Returns the sections found, tokens, and model name for this batch.
    """
    start_page, end_page = page_nums[0], page_nums[-1]
    
    system_prompt = prompt_template.format(
        DYNAMIC_CHAPTER_NAME=chapter_name,
        DYNAMIC_PAGE_RANGE=f"{start_page}-{end_page}",
        DYNAMIC_CONTEXT=context_str
    )
    
    query = "Identify all sections, subsections, and their hierarchical relationships visible in these pages. Use the page numbers shown on each image for accurate mapping. Adhere to all guidelines and context provided in the system prompt."
    
    sections_from_batch = []
    input_tokens = 0
    output_tokens = 0
    model_used = None
    
    retries = 0
    max_retries = 3
    while retries < max_retries:
        annotated_paths = [add_page_number_to_image(p, n) for p, n in zip(original_paths, page_nums)]
        try:
            result = llm_client.ask(
                query=query, system_prompt=system_prompt, image_paths=annotated_paths,
                json_mode=True, pydantic_model=SectionMappingResponse,
                model_name=model_name
            )
            
            input_tokens = result.get("input_tokens", 0)
            output_tokens = result.get("output_tokens", 0)
            model_used = result.get("model_name")
            
            # Add chapter name to each section found in this batch
            parsed_sections = [s.model_dump() for s in result["content"].sections]
            for section in parsed_sections:
                section["chapter"] = chapter_name
            sections_from_batch.extend(parsed_sections)
            
            break # Success
        except Exception as e:
            retries += 1
            logger.warning(f"Retry {retries}/{max_retries} for batch {start_page}-{end_page} in '{chapter_name}': {e}")
            time.sleep(2 ** retries)
            if retries >= max_retries:
                logger.error(f"Failed to process batch {start_page}-{end_page} after {max_retries} retries.")
        finally:
            cleanup_temp_images(annotated_paths)
            
    return sections_from_batch, input_tokens, output_tokens, model_used


def main():
    """Main entry point for processing a chapter JSON to find sections."""
    parser = argparse.ArgumentParser(description="Extracts section information from a document based on a chapter mapping file.")
    parser.add_argument("chapter_json_path", type=str, help="Path to the _chapters.json file.")
    parser.add_argument("images_root_path", type=str, help="Path to the root directory containing document image folders.")
    parser.add_argument("-o", "--output", default="section_mappings", help="Directory to save the final section mapping JSON file.")
    parser.add_argument("--log-file", type=str, default=None, help="Specify a dedicated log file for this run.")
    parser.add_argument("--prompt-file", type=str, default="section_prompt.md", help="Path to the markdown file with the section prompt template.")
    parser.add_argument("--batch-size", type=int, default=10, help="Number of pages to process in a single LLM call.")
    args = parser.parse_args()

    if args.log_file:
        define_log_level(name="step_3_section_finding", log_filename=args.log_file)

    os.makedirs(args.output, exist_ok=True)
    
    doc_name = ""
    try:
        with open(args.chapter_json_path, 'r') as f:
            chapter_data = json.load(f)
        
        doc_name = chapter_data["document_name"]
        chapters_to_process = chapter_data.get("chapters", [])
        images_root = args.images_root_path
        
        total_pages = chapter_data.get("total_pages")
        if total_pages is None:
            logger.warning("'total_pages' not found in chapter JSON. Calculating from image files.")
            doc_images_path = os.path.join(images_root, doc_name)
            if os.path.isdir(doc_images_path):
                total_pages = len([f for f in os.listdir(doc_images_path) if f.lower().endswith((".png", ".jpg", ".jpeg"))])
            else:
                logger.error(f"Image directory for '{doc_name}' not found at {doc_images_path}. Cannot determine total pages.")
                total_pages = 0
        
        logger.info(f"--- Starting Step 3: Section Finding for document: {doc_name} ---")
        
        prompt_template = load_prompt_template(args.prompt_file)
        llm_client = LLMClient(provider="openai")
        model_name = os.getenv("SECTION_EXTRACTION_MODEL")
        output_file = os.path.join(args.output, f"{doc_name}_sections.json")

        all_sections = []
        total_input_tokens = 0
        total_output_tokens = 0
        model_used = None
        processed_pages = set()

        # --- REFACTORED: Load existing data to resume ---
        if os.path.exists(output_file):
            try:
                with open(output_file, 'r') as f:
                    existing_data = json.load(f)
                    all_sections = existing_data.get("section_mappings", [])
                    total_input_tokens = existing_data.get("total_input_tokens", 0)
                    total_output_tokens = existing_data.get("total_output_tokens", 0)
                    model_used = existing_data.get("model_name")
                    # Determine which pages have already been processed
                    for section in all_sections:
                        start = section.get('start_page', 0)
                        end = section.get('end_page') or start
                        for page in range(start, end + 1):
                            processed_pages.add(page)
                if processed_pages:
                    logger.info(f"Resuming progress. Found {len(all_sections)} sections covering {len(processed_pages)} pages.")
            except (json.JSONDecodeError, KeyError) as e:
                logger.warning(f"Could not parse existing file {output_file}. Starting fresh. Error: {e}")
                # Reset all state variables
                all_sections, total_input_tokens, total_output_tokens, processed_pages, model_used = [], 0, 0, set(), None

        # --- REFACTORED: Main loop now iterates through chapters and then batches ---
        for chapter in tqdm(chapters_to_process, desc=f"Processing chapters for {doc_name}"):
            chapter_name = chapter.get("chapter")
            page_range = range(chapter["start_page"], chapter["end_page"] + 1)
            
            images_folder = os.path.join(images_root, doc_name)
            image_files = sorted([f for f in os.listdir(images_folder) if f.lower().endswith((".png", ".jpg", ".jpeg"))],
                                 key=lambda n: int("".join(filter(str.isdigit, os.path.splitext(n)[0])) or 0))

            def get_page_num(fname: str) -> int:
                return int("".join(filter(str.isdigit, os.path.splitext(fname)[0])) or 0)

            chapter_image_files = [f for f in image_files if get_page_num(f) in page_range]

            # --- This is the new inner loop that processes BATCHES ---
            for i in tqdm(range(0, len(chapter_image_files), args.batch_size), desc=f"  Batches for '{chapter_name}'", leave=False):
                batch_files = chapter_image_files[i : i + args.batch_size]
                page_nums = [get_page_num(f) for f in batch_files]

                # --- RESUME LOGIC: Skip batch if all its pages are already processed ---
                if all(p in processed_pages for p in page_nums):
                    continue

                original_paths = [os.path.join(images_folder, f) for f in batch_files]
                start_page = page_nums[0]

                # Build context for the current batch
                context_str = build_context_prompt(all_sections, start_page)
                
                # --- A single LLM call happens here ---
                new_sections_from_batch, batch_input, batch_output, batch_model_used = process_batch(
                    original_paths=original_paths,
                    page_nums=page_nums,
                    chapter_name=chapter_name,
                    context_str=context_str,
                    llm_client=llm_client,
                    prompt_template=prompt_template,
                    model_name=model_name
                )
                if batch_model_used:
                    model_used = batch_model_used

                # --- SAVE AFTER LLM CALL: If new sections were found, update and save ---
                if new_sections_from_batch:
                    # Add new sections to the master list
                    all_sections.extend(new_sections_from_batch)
                    
                    # Update total token counts
                    total_input_tokens += batch_input
                    total_output_tokens += batch_output
                    
                    # Add newly processed pages to our set
                    for sec in new_sections_from_batch:
                        s, e = sec.get('start_page', 0), sec.get('end_page') or sec.get('start_page', 0)
                        for p in range(s, e + 1): processed_pages.add(p)

                    # Clean, update parent ranges, and save to disk
                    logger.info(f"Saving progress after processing batch {page_nums[0]}-{page_nums[-1]}...")
                    all_sections = save_progress(
                        output_file, doc_name, all_sections, total_input_tokens, total_output_tokens, model_used
                    )

        # --- FINAL PROCESSING (UNCHANGED) ---
        logger.info("All batches processed. Performing final cleanup and gap analysis.")
        
        if not all_sections and total_pages > 0 and chapters_to_process:
            logger.warning("No sections were identified. Creating default sections based on chapter boundaries.")
            for chapter_info in chapters_to_process:
                default_section = {
                    "section": chapter_info['chapter'],
                    "chapter": chapter_info['chapter'],
                    "start_page": chapter_info['start_page'],
                    "end_page": chapter_info['end_page'],
                    "section_level": 1,
                    "parent_section": None,
                    "section_type": "main_content"
                }
                all_sections.append(default_section)
        else:
            extend_sections_to_fill_gaps(all_sections, total_pages)

        # Final consistency check
        update_parent_section_ranges(all_sections)

        final_output = {
            "document_name": doc_name,
            "total_sections": len(all_sections),
            "total_pages": total_pages,
            "total_input_tokens": total_input_tokens,
            "total_output_tokens": total_output_tokens,
            "model_name": model_used,
            "section_mappings": all_sections,
        }
        with open(output_file, 'w') as f:
            json.dump(final_output, f, indent=4)
        
        logger.success(f"Successfully completed section finding for {doc_name}. Final output at: {output_file}. "
                       f"Model used: {model_used}. Tokens: {total_input_tokens} in, {total_output_tokens} out.")

    except Exception as e:
        logger.exception(f"A critical error occurred: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()