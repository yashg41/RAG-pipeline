import os
import shutil
import sys
import argparse
import fitz  # PyMuPDF

# Import the logger AND the function to re-initialize it
from logger import logger, define_log_level


def split_single_pdf_to_images(pdf_path: str, output_root: str, zoom: float, overwrite: bool) -> None:
    """
    Splits all pages of a single PDF file into JPG images.
    """
    try:
        filename = os.path.basename(pdf_path)
        base_filename = os.path.splitext(filename)[0]
        dest_dir = os.path.join(output_root, base_filename)
        
        logger.info(f"Starting PDF to image conversion for: {filename}")
        
        # 1. Validate PDF before processing
        try:
            with fitz.open(pdf_path) as doc:
                if doc.page_count == 0:
                    logger.error(f"Skipping {filename}: PDF has no pages.")
                    return
        except Exception as validate_err:
            logger.error(f"Skipping {filename}: PDF is broken or unreadable: {validate_err}")
            return

        # 2. Handle overwriting existing output
        if overwrite and os.path.exists(dest_dir):
            logger.info(f"Overwrite enabled. Removing existing directory: {dest_dir}")
            shutil.rmtree(dest_dir)

        # 3. Create destination directory
        os.makedirs(dest_dir, exist_ok=True)

        # 4. Process and split the PDF
        with fitz.open(pdf_path) as doc:
            page_count = len(doc)
            mat = fitz.Matrix(zoom, zoom)
            
            logger.info(f"Found {page_count} pages. Converting to images...")
            
            for i, page in enumerate(doc):
                try:
                    pix = page.get_pixmap(matrix=mat)
                    image_path = os.path.join(dest_dir, f"page_{i + 1:04d}.jpg")
                    pix.save(image_path)
                except Exception as page_error:
                    logger.warning(f"Failed to extract page {i + 1} from {filename}: {page_error}")
                    continue
            
            logger.info(f"Successfully processed {filename}. Images saved in: {dest_dir}")

    except Exception as pdf_error:
        logger.exception(f"A critical error occurred while processing PDF {pdf_path}: {pdf_error}")
        if 'dest_dir' in locals() and os.path.isdir(dest_dir) and not os.listdir(dest_dir):
            shutil.rmtree(dest_dir)


def main():
    """
    Main entry point for the script. Parses command-line arguments and
    initiates the PDF splitting process.
    """
    parser = argparse.ArgumentParser(
        description="Split a single PDF file into a series of JPG images, one per page."
    )
    
    # --- ARGUMENT PARSING MODIFICATIONS ---
    parser.add_argument("pdf_path", type=str, help="The full path to the input PDF file.")
    parser.add_argument("-o", "--output", default="images_per_doc")
    parser.add_argument("-z", "--zoom", type=float, default=2.0)
    parser.add_argument("--overwrite", action="store_true")

    # Add the new argument to accept a specific log file name
    parser.add_argument("--log-file", type=str, default=None, help="Specify a dedicated log file for this run.")
    
    args = parser.parse_args()

    # Re-initialize the logger to use the specific log file if provided by main.py
    if args.log_file:
        define_log_level(name="step_1_splitter", log_filename=args.log_file)

    # Check if the input PDF file exists before proceeding
    if not os.path.isfile(args.pdf_path):
        logger.error(f"Input file not found: {args.pdf_path}")
        sys.exit(1)

    # Call the main processing function with the parsed arguments
    split_single_pdf_to_images(
        pdf_path=args.pdf_path,
        output_root=args.output,
        zoom=args.zoom,
        overwrite=args.overwrite
    )


if __name__ == "__main__":
    main()