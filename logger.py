from loguru import logger
import sys
from datetime import datetime
from pathlib import Path

# Assuming PROJECT_ROOT is the root directory of the project
PROJECT_ROOT = Path(__file__).parent

def define_log_level(print_level="INFO", logfile_level="DEBUG", name: str = None, log_filename: str = None):
    """
    Adjust the log level and optionally set a specific log file path.
    This function RECONFIGURES the single, imported logger instance.
    """
    # Create the logs directory if it doesn't exist
    (PROJECT_ROOT / "logs").mkdir(exist_ok=True)

    # If a specific filename is given, use it. Otherwise, create a timestamped one.
    if log_filename:
        # Sanitize filename to prevent directory traversal issues
        safe_filename = Path(log_filename).name
        log_file_path = PROJECT_ROOT / f"logs/{safe_filename}"
    else:
        current_date = datetime.now()
        formatted_date = current_date.strftime("%Y%m%d%H%M%S")
        log_name = f"{name}_{formatted_date}" if name else f"_{formatted_date}"
        log_file_path = PROJECT_ROOT / f"logs/{log_name}.log"

    # Reconfigure the existing logger
    logger.remove()
    logger.add(sys.stderr, level=print_level)
    
    # Use a more detailed format for the log file and set it to append mode
    logger.add(
        log_file_path,
        level=logfile_level,
        format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{function}:{line} - {message}",
        mode="a"  # IMPORTANT: Append to the file instead of overwriting
    )
    return logger

# The logger is not configured here by default.
# It will be configured by the first script that calls define_log_level().

if __name__ == "__main__":
    # This block only runs if you execute 'python logger.py' directly for testing.
    define_log_level(name="test")
    logger.info("Starting application test")
    logger.debug("Debug message")
    logger.warning("Warning message")
    logger.error("Error message")