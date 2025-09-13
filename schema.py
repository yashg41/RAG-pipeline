from pydantic import BaseModel, Field
from typing import List, Optional, Literal, Dict




class ChapterMapping(BaseModel):
    chapter: str = Field(..., description="Name of the chapter as it appears")
    start_page: int = Field(..., description="The page number where this chapter starts")
    end_page: Optional[int] = Field(None, description="The page number where this chapter ends (can be same as start_page), if the chapter is not complete, leave it as None, if any doubt leave it as None")


class ChapterMappingResponse(BaseModel):
    chapters: List[ChapterMapping]

########################################################

class SectionMapping(BaseModel):
    section: str = Field(..., description="The section name/title exactly as it appears")
    chapter: str = Field(..., description="The chapter this section belongs to")
    start_page: int = Field(..., description="The page number where this section starts")
    end_page: int = Field(..., description="The page number where this section ends (can be same as start_page)")
    section_level: int = Field(..., ge=1, description="Hierarchical level (1=main section, 2=subsection, 3=sub-subsection)")
    parent_section: Optional[str] = Field(None, description="Name of the parent section if this is a subsection (null for main sections)")
    # is_content_holder: bool = Field(..., description="""True if section contains actual content after its heading, False if it's just a heading for the following subsections.
    #                                 CRITICAL RULE: Do not ignore content that appears on the same page as a heading. If a heading for 'Section X' appears, followed by bullet points, and 'Section X.1' starts on the next page, 'Section X' IS a content holder.""")
    subsections: Optional[List[str]] = Field(default_factory=list, description="List of subsection names under this section")
    section_type: Literal["cover", "toc", "summary", "revision", "definitions", "main_content", "appendix", "other"] = Field(..., description="Type of section for categorization")


class SectionMappingResponse(BaseModel):
    sections: List[SectionMapping]


def get_section_mapping_schema():
    return SectionMappingResponse.model_json_schema()

########################################################


class TableEntry(BaseModel):
    title: Optional[str] = Field(None)
    content: str = Field(..., description="Table in markdown format. Make sure to include the entire table, all the details right here")
    page: int = Field(...)

class ImageEntry(BaseModel):
    description: str = Field(..., description="Detailed description of the image or diagram, make sure to cover all the details of the image")
    page: int = Field(...)
    type: Literal["diagram", "chart", "photo", "illustration", "other"] = Field(...)

class ListEntry(BaseModel):
    type: Literal["bullet", "numbered", "checklist"] = Field(...)
    content: str = Field(...)

class ContentExtraction(BaseModel):
    section: str = Field(..., description="The section name/title exactly as it appears")
    start_page: int = Field(..., description="The page number where this content starts")
    end_page: int = Field(..., description="The page number where this content ends (can be same as start_page)")
    content: str = Field(..., description="The complete content of the section including all text, preserving formatting. NO TABLE DATA SHOULD BE IN THE CONTENT FIELD")
    tables: Optional[List[TableEntry]] = Field(
        default_factory=list,
        description=(
            "All Tables found must be in this field. "
            "even if they appear relevant. Do not convert tables to text or place them in other sections. "
            "Each table must be understood, preserved in its entirety, and extracted in **HTML format** "
            "to maintain structure and readability. Read all content inside each table carefully before extraction."
        ))
    images: Optional[List[ImageEntry]] = Field(default_factory=list, 
                                               description=("Images/diagrams found in this section, carefully go through the image and understand it, Describe the image with the help"
                                                            "of the text around it. DO NOT ASSUME ANYTHING, only use the text around the image to understand it's importance and relevance to the section."
                                                            "make sure to make it as descriptive as possible, if its a flowchart,explain the flow, if its a diagram,explain the meaning, if its chart explain the data points and the relationships between them etc"))

class ContentExtractionResponse(BaseModel):
    extracted_sections: List[ContentExtraction]

def get_content_extraction_schema():
    return ContentExtractionResponse.model_json_schema()

########################################################


class FormsAndChecklistExtraction(BaseModel):
    documentName: Optional[str] = Field(None, description="The name/title of the form or checklist document")
    revDate: Optional[str] = Field(None, description="Revision date in YYYY-MM-DD format, or null if not available")
    RevNo: Optional[str] = Field(None, description="Revision number as a string, or null if not available")
    originalText: str = Field(..., description="Short descriptive paragraph with keywords about the form/checklist content")
    shortSummary: str = Field(..., description="Paragraph with 5 highlighted points summarizing the key aspects of the form/checklist")


def get_forms_and_checklist_schema():
    return FormsAndChecklistExtraction.model_json_schema()