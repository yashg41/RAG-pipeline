import json
import re
import sys
import os
import argparse
from pathlib import Path
from collections import defaultdict
from typing import Any, Dict, List, Tuple
import datetime
import copy

# --- Logger Setup ---
# This setup allows the script to be run standalone or as part of the pipeline
# It will use the custom logger when called from the main controller.
try:
    from logger import logger, define_log_level
except ImportError:
    import logging
    logger = logging.getLogger(__name__)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    def define_log_level(name: str, log_filename: str):
        """Fallback logger setup if the custom logger module is not found."""
        handler = logging.FileHandler(log_filename)
        formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.info(f"Using fallback logger for {name}, outputting to {log_filename}")


# --- Robust Helper Functions (from Original Script) ---

def clean_name(section_name: Any) -> str | None:
    """Lower‑cases and strips non‑alphanumerics from a string-convertible input."""
    if section_name is None:
        return None
    cleaned = re.sub(r"[^a-zA-Z0-9]", "", str(section_name)).lower()
    return cleaned if cleaned else None


def get_page_proximity(child: Dict, parent: Dict | None) -> float:
    """
    Calculates the page gap between a child and parent section.
    Returns float('inf') if the parent is invalid, ensuring it won't be chosen
    as the 'closest' parent in a tie-breaker.
    """
    if not parent or "start_page" not in parent or "end_page" not in parent:
        return float('inf')
    
    # Check for missing keys in child as well for safety
    child_start = child.get("start_page")
    child_end = child.get("end_page")
    if child_start is None or child_end is None:
        return float('inf')

    # Overlap or containment
    if parent["start_page"] <= child_start <= parent["end_page"] or \
       child_start <= parent["start_page"] <= child_end:
        return 0
    
    # Disjoint ranges
    return float(max(0, child_start - parent["end_page"], parent["start_page"] - child_end))


def is_within_pages(child: Dict, parent: Dict | None) -> bool:
    """Checks if the child's page range is fully contained within the parent's."""
    if not parent or "start_page" not in parent or "end_page" not in parent:
        return False
    
    child_start = child.get("start_page")
    child_end = child.get("end_page")
    if child_start is None or child_end is None:
        return False
        
    return parent["start_page"] <= child_start and parent["end_page"] >= child_end


# --- Hierarchical Tree Building (from Original Script) ---

# Define a type alias for our tree node for clarity
TreeNode = Dict[str, Any]

def build_tree(section_mappings: List[Dict]) -> List[TreeNode]:
    """
    Builds a detailed hierarchical tree from a flat list of section mappings.
    Uses a unique ID for each node to handle duplicate section names.
    This version relies on the 'parent_unique_id' field created by the new processor.
    """
    # Create a map of all nodes by their unique ID.
    node_map: Dict[str, TreeNode] = {
        section['unique_id']: {
            "data": section,
            "children": []
        } for section in section_mappings
    }

    root_nodes = []
    for node in node_map.values():
        parent_id = node['data'].get('parent_unique_id')
        if parent_id and parent_id in node_map:
            # This node is a child, so add it to its parent's children list.
            node_map[parent_id]['children'].append(node)
        else:
            # This node has no parent, so it's a root node.
            root_nodes.append(node)

    return root_nodes


def _transform_and_plan_node_recursive(node: TreeNode) -> Dict:
    """Recursively transforms a single node into the desired extraction plan format."""
    fields_to_copy = ["section", "chapter", "start_page", "end_page", "section_level", "section_type", "parent_section"]
    plan_node = {key: node['data'].get(key) for key in fields_to_copy if node['data'].get(key) is not None}
    plan_node['extract_content'] = True
    children = sorted(node.get('children', []), key=lambda x: x['data'].get('start_page', 0))
    plan_node['subsections'] = [_transform_and_plan_node_recursive(child) for child in children]
    return plan_node


def create_hierarchical_extraction_plan(sections_tree: List[TreeNode]) -> List[Dict]:
    """Generates the hierarchical extraction plan from the resolved section mappings tree."""
    sorted_forest = sorted(sections_tree, key=lambda x: x['data'].get('start_page', 0))
    return [_transform_and_plan_node_recursive(root_node) for root_node in sorted_forest]


# --- New Function (from new code) ---
def adjust_parent_page_ranges_recursive(node: Dict):
    """
    Recursively traverses the tree BOTTOM-UP to expand parent page ranges
    to encompass all of their children's page ranges. This "heals" page range anomalies.
    """
    # 1. Go to the deepest children first (bottom-up approach).
    if "subsections" in node and node["subsections"]:
        for child_node in node["subsections"]:
            adjust_parent_page_ranges_recursive(child_node)

    # 2. Now that all children have been adjusted, we can process the current node.
    original_start = node.get("start_page")
    original_end = node.get("end_page")

    new_start = original_start if original_start is not None else float('inf')
    new_end = original_end if original_end is not None else float('-inf')

    # Find the absolute minimum start page and maximum end page among all direct children.
    if "subsections" in node and node["subsections"]:
        for child_node in node["subsections"]:
            child_start = child_node.get("start_page")
            child_end = child_node.get("end_page")
            if child_start is not None:
                new_start = min(new_start, child_start)
            if child_end is not None:
                new_end = max(new_end, child_end)

    # 3. Update the current node's page range with the newly calculated bounds.
    if new_start != float('inf'):
        node["start_page"] = new_start
    if new_end != float('-inf'):
        node["end_page"] = new_end


# --- Main Processing Logic (from new code) ---

def process_section_mappings(data: dict) -> Tuple[dict, dict]:
    """
    Main processor: Cleans, validates, and resolves conflicts in section data.
    Now with more intelligent stub creation for unfulfilled parent claims.
    """
    PROXIMITY_THRESHOLD = 1
    processed_data = json.loads(json.dumps(data))
    sections: List[Dict[str, Any]] = processed_data.get("section_mappings", [])
    if not sections:
        logger.warning("Warning: No 'section_mappings' found.")
        return data, {}

    # Initialize the report dictionary
    audit_report = {
        "document_info": {"original_sections_count": len(sections)},
        "audit_trail": {
            "added": {"stubs_generated": [], "merged_sections_created": []},
            "removed": {"sections_merged_away": []},
            "modified": {
                "parent_reassigned": [],
                "dangling_parent_removed": [],
                "cycle_broken_at": [],
                "flagged_as_ambiguous": []
            }
        },
        "final_stats": {}
    }

    logger.info("Step 1 – Normalising names & initializing helper fields")
    for i, sec in enumerate(sections):
        sec["original_index"] = i # Add original index for stable tracking
        sec["cleaned_section"] = clean_name(sec.get("section"))
        sec["cleaned_parent_section"] = clean_name(sec.get("parent_section"))
        # Use a more robust unique ID that doesn't rely on page number alone
        sec["unique_id"] = f"{sec['cleaned_section']}-{sec.get('start_page', 'na')}-{i}"
        sec["subsections"] = sec.get("subsections") or []
        sec["cleaned_subsections"] = [clean_name(s) for s in sec["subsections"] if s]
        sec["flag"] = 0
        
    # Create a snapshot of the original state for comparison later
    original_sections_map = {s['unique_id']: copy.deepcopy(s) for s in sections}

    logger.info("Step 3 – Fixing dangling parent references")
    all_clean_names = {s["cleaned_section"] for s in sections if s["cleaned_section"]}
    for sec in sections:
        if sec["cleaned_parent_section"] and sec["cleaned_parent_section"] not in all_clean_names:
            if sec.get('section_type') != 'stub_generated':
                audit_report["audit_trail"]["modified"]["dangling_parent_removed"].append({
                    "section": sec['section'], "page": sec.get('start_page')
                })
            sec["parent_section"], sec["cleaned_parent_section"] = None, None

    logger.info("Step 4 – Handling duplicate sections")
    grouped_by_key = defaultdict(list)
    for sec in sections:
        if sec["cleaned_section"]: grouped_by_key[(clean_name(sec.get("chapter")) or "__NO_CHAPTER__", sec["cleaned_section"])].append(sec)
    sections_to_add, ids_to_remove = [], set()
    for (chap_key, name), group in grouped_by_key.items():
        if len(group) <= 1: continue
        parents_are_similar = len({s["cleaned_parent_section"] for s in group}) == 1
        group.sort(key=lambda x: x.get("start_page", 0))
        pages_are_proximal = all((group[i+1].get("start_page", 0) - group[i].get("end_page", 0)) <= PROXIMITY_THRESHOLD for i in range(len(group) - 1))
        if parents_are_similar and pages_are_proximal:
            base = group[0]
            all_subsections = {sub for s in group for sub in (s.get("subsections") or [])}
            merged = {"section": base["section"], "chapter": base.get("chapter"), "start_page": min(s.get("start_page", 0) for s in group), "end_page": max(s.get("end_page", 0) for s in group), "section_level": base.get("section_level", 1), "parent_section": base.get("parent_section"), "subsections": sorted(list(all_subsections)), "section_type": "merged_section", "cleaned_section": base["cleaned_section"], "cleaned_parent_section": base.get("cleaned_parent_section"), "cleaned_subsections": sorted([clean_name(s) for s in all_subsections if s]), "flag": 0}
            merged["unique_id"] = f"{merged['cleaned_section']}-{merged.get('start_page', 'N/A')}-merged"
            sections_to_add.append(merged)
            ids_to_remove.update(s["unique_id"] for s in group)
            audit_report["audit_trail"]["added"]["merged_sections_created"].append({
                "new_section": merged["section"], "merged_ids": [s["unique_id"] for s in group]
            })
            for s in group:
                audit_report["audit_trail"]["removed"]["sections_merged_away"].append({
                    "section": s['section'], "page": s.get('start_page')
                })
        else:
            for s in group: 
                s["flag"] = 1
                audit_report["audit_trail"]["modified"]["flagged_as_ambiguous"].append(s["unique_id"])

    if ids_to_remove:
        sections = [s for s in sections if s["unique_id"] not in ids_to_remove]
        sections.extend(sections_to_add)
        
    name_to_chapters = defaultdict(set)
    for sec in sections:
        if sec["cleaned_section"]: name_to_chapters[sec["cleaned_section"]].add(clean_name(sec.get("chapter")))
    for sec in sections:
        if sec["cleaned_section"] and len(name_to_chapters[sec["cleaned_section"]]) > 1:
            if sec['unique_id'] not in audit_report["audit_trail"]["modified"]["flagged_as_ambiguous"]:
                 audit_report["audit_trail"]["modified"]["flagged_as_ambiguous"].append(sec["unique_id"])
            sec["flag"] = 1

    logger.info("Step 5 – Resolving hierarchy conflicts (Unified Approach)")
    section_lookup_by_id = {s["unique_id"]: s for s in sections}
    cleaned_name_to_objects = defaultdict(list)
    for sec in sections:
        if sec.get("cleaned_section"): cleaned_name_to_objects[sec["cleaned_section"]].append(sec)

    child_to_parent_candidates = defaultdict(set)
    for sec in sections:
        for child_cleaned_name in sec.get("cleaned_subsections", []):
            if child_cleaned_name: child_to_parent_candidates[child_cleaned_name].add(sec["unique_id"])
        child_self_claim = sec.get("cleaned_parent_section")
        if child_self_claim:
            potential_parent_objs = cleaned_name_to_objects.get(child_self_claim, [])
            for p_obj in potential_parent_objs:
                if sec.get("cleaned_section"): child_to_parent_candidates[sec["cleaned_section"]].add(p_obj["unique_id"])

    for child_obj in sections:
        child_cleaned_name = child_obj.get("cleaned_section")
        if not child_cleaned_name: continue
        potential_parent_ids = list(child_to_parent_candidates.get(child_cleaned_name, []))
        if not potential_parent_ids: continue
        potential_parent_objs = [section_lookup_by_id.get(pid) for pid in potential_parent_ids if section_lookup_by_id.get(pid)]
        if not potential_parent_objs: continue
        
        closest_parent = min(potential_parent_objs, key=lambda p: get_page_proximity(child_obj, p))
        child_claims_no_parent = child_obj.get("parent_section") is None
        is_level_one = child_obj.get("section_level") == 1
        chapters_are_different = clean_name(child_obj.get("chapter")) != clean_name(closest_parent.get("chapter"))
        is_out_of_range = get_page_proximity(child_obj, closest_parent) > PROXIMITY_THRESHOLD
        if child_claims_no_parent and is_level_one and chapters_are_different and is_out_of_range:
            continue
            
        chosen_parent_id = None
        if len(potential_parent_objs) == 1:
            chosen_parent_id = potential_parent_objs[0]["unique_id"]
        else:
            best_parent = min(potential_parent_objs, key=lambda p: (get_page_proximity(child_obj, p), -p.get("section_level", -1), p.get("section", "")))
            chosen_parent_id = best_parent["unique_id"]

        if chosen_parent_id:
            child_obj["parent_unique_id"] = chosen_parent_id
            new_parent_obj = section_lookup_by_id.get(chosen_parent_id)
            if new_parent_obj:
                child_obj["parent_section"] = new_parent_obj["section"]
                child_obj["cleaned_parent_section"] = new_parent_obj["cleaned_section"]
                original_section = original_sections_map.get(child_obj.get("unique_id"))
                if original_section:
                    original_parent = original_section.get("parent_section")
                    if original_parent != new_parent_obj["section"]:
                         audit_report["audit_trail"]["modified"]["parent_reassigned"].append({
                             "section": child_obj['section'], "page": child_obj.get('start_page'),
                             "old_parent": original_parent, "new_parent": new_parent_obj['section']
                         })

    logger.info("Step 6 – Detecting and breaking circular dependencies using unique_id")
    path_ids, visited_ids, recursion_stack_ids, cycles_found = [], set(), set(), []
    def detect_cycle_util(node_id):
        if node_id in visited_ids: return
        visited_ids.add(node_id)
        recursion_stack_ids.add(node_id)
        path_ids.append(node_id)
        node = section_lookup_by_id.get(node_id)
        if node and node.get("parent_unique_id"):
            parent_id = node["parent_unique_id"]
            if parent_id in recursion_stack_ids:
                cycles_found.append(list(path_ids[path_ids.index(parent_id):]))
            else:
                detect_cycle_util(parent_id)
        path_ids.pop()
        recursion_stack_ids.remove(node_id)
    for section_id in section_lookup_by_id:
        if section_id not in visited_ids: detect_cycle_util(section_id)
    if cycles_found:
        all_broken_nodes = set()
        for cycle in cycles_found:
            if set(cycle).issubset(all_broken_nodes): continue
            cycle_nodes = [section_lookup_by_id[cid] for cid in cycle if cid in section_lookup_by_id]
            if not cycle_nodes: continue
            node_to_break = max(cycle_nodes, key=lambda x: x.get("section_level", -1))
            audit_report["audit_trail"]["modified"]["cycle_broken_at"].append({
                "section": node_to_break['section'], "page": node_to_break.get('start_page')
            })
            node_to_break["parent_unique_id"] = None
            node_to_break["parent_section"] = None
            node_to_break["cleaned_parent_section"] = None
            all_broken_nodes.add(node_to_break["unique_id"])

    logger.info("Step 7 – Creating stubs for unfulfilled parent claims")
    final_parent_to_children = defaultdict(list)
    for sec in sections:
        parent_id = sec.get("parent_unique_id")
        if parent_id:
            final_parent_to_children[parent_id].append(sec)

    stubs_to_add_final = []
    stubs_generated_count = 0
    for parent in sections:
        actual_children_names = {c["cleaned_section"] for c in final_parent_to_children.get(parent["unique_id"], [])}
        for claimed_child_name in parent["cleaned_subsections"]:
            if claimed_child_name and claimed_child_name not in actual_children_names:
                stub = {
                    "section": claimed_child_name.capitalize(), "chapter": parent.get("chapter"),
                    "start_page": parent.get("start_page"), "end_page": parent.get("end_page"),
                    "section_level": (parent.get("section_level") or 0) + 1,
                    "parent_section": parent.get("section"), "subsections": [], "section_type": "stub_generated",
                    "cleaned_section": claimed_child_name, "cleaned_parent_section": parent["cleaned_section"],
                    "cleaned_subsections": [], "flag": 0,
                    "parent_unique_id": parent["unique_id"]
                }
                stub["unique_id"] = f"{stub['cleaned_section']}-{stub.get('start_page', 'N/A')}-finalstub{stubs_generated_count}"
                stubs_to_add_final.append(stub)
                audit_report["audit_trail"]["added"]["stubs_generated"].append({
                    "section": stub["section"], "parent": parent["section"]
                })
                stubs_generated_count += 1
    
    sections.extend(stubs_to_add_final)

    logger.info("Final Step – Rebuilding subsection lists from resolved parent links")
    section_lookup_by_id = {s["unique_id"]: s for s in sections}
    for s in sections: s["subsections"] = []
    for s in sections:
        parent_id = s.get("parent_unique_id")
        if parent_id and parent_id in section_lookup_by_id:
            parent_obj = section_lookup_by_id[parent_id]
            if s["section"] not in parent_obj["subsections"]:
                parent_obj["subsections"].append(s["section"])
    
    # Finalize Audit Report
    audit_report["final_stats"]["initial_section_count"] = len(original_sections_map)
    audit_report["final_stats"]["final_section_count"] = len(sections)
    audit_report["final_stats"]["stubs_generated"] = len(audit_report["audit_trail"]["added"]["stubs_generated"])
    audit_report["final_stats"]["merged_sections_created"] = len(audit_report["audit_trail"]["added"]["merged_sections_created"])
    audit_report["final_stats"]["sections_added"] = audit_report["final_stats"]["stubs_generated"] + audit_report["final_stats"]["merged_sections_created"]
    audit_report["final_stats"]["sections_removed"] = len(audit_report["audit_trail"]["removed"]["sections_merged_away"])
    modified_count = (len(audit_report["audit_trail"]["modified"]["parent_reassigned"]) +
                    len(audit_report["audit_trail"]["modified"]["dangling_parent_removed"]) +
                    len(audit_report["audit_trail"]["modified"]["cycle_broken_at"]))
    audit_report["final_stats"]["sections_modified"] = modified_count

    processed_data["section_mappings"] = sections
    return processed_data, audit_report


def main():
    """Main execution function: Parses arguments, runs processing, and saves outputs."""
    parser = argparse.ArgumentParser(description="Clean, resolve, and validate section mapping data for a single JSON file.")
    parser.add_argument("input_json_path", type=str, help="Path to the input sections.json file.")
    parser.add_argument("--log-file", type=str, help="Name of the shared log file.", required=False)
    args = parser.parse_args()

    if args.log_file:
        define_log_level(name=f"step_4_{Path(args.input_json_path).stem}", log_filename=args.log_file)

    input_path = Path(args.input_json_path)
    if not input_path.is_file():
        logger.error(f"Input file not found: {input_path}")
        sys.exit(1)
        
    logger.info(f"--- Starting Step 4: Redefining sections for {input_path.name} ---")

    output_dir_processed = Path("resolved_section_mappings")
    output_dir_summary = Path("conflict_summaries")
    output_dir_processed.mkdir(parents=True, exist_ok=True)
    output_dir_summary.mkdir(parents=True, exist_ok=True)

    output_path_processed = output_dir_processed / input_path.name
    summary_filename = f"{input_path.stem}_summary.json"
    output_path_summary = output_dir_summary / summary_filename
    
    try:
        logger.info(f"Reading from: {input_path}")
        with open(input_path, "r", encoding="utf-8") as f:
            raw_data = json.load(f)

        processed_data, audit_report = process_section_mappings(raw_data)

        # The `section_mappings` in processed_data is the final, flat, cleaned list.
        final_sections_flat = processed_data.get("section_mappings", [])

        # --- Generate the HIERARCHICAL extraction plan ---
        logger.info("Generating hierarchical extraction plan...")
        sections_tree = build_tree(final_sections_flat)
        extraction_plan_hierarchical = create_hierarchical_extraction_plan(sections_tree)
        
        # --- Heal page ranges in the hierarchical plan ---
        logger.info("Adjusting parent page ranges to encompass all children...")
        for root_node in extraction_plan_hierarchical:
            adjust_parent_page_ranges_recursive(root_node)

        processed_data["extraction_plan"] = extraction_plan_hierarchical
        logger.info(f"Generated hierarchical extraction plan with {len(final_sections_flat)} total items.")

        logger.info(f"Saving processed data to: {output_path_processed}")
        with open(output_path_processed, "w", encoding="utf-8") as f:
            json.dump(processed_data, f, indent=2)

        logger.info(f"Saving conflict summary (audit report) to: {output_path_summary}")
        with open(output_path_summary, "w", encoding="utf-8") as f:
            json.dump(audit_report, f, indent=2)

        logger.info(f"--- Step 4 finished successfully for {input_path.name} ---")

    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON in file {input_path.name}: {e}")
        sys.exit(1)
    except Exception as e:
        logger.error(f"An unexpected error occurred while processing {input_path.name}: {e}", exc_info=True)
        sys.exit(1)

if __name__ == "__main__":
    main()