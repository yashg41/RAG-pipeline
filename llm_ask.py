import os
import json
from openai import OpenAI
import base64
from google import genai
from google.genai import types
from google.genai.types import Part, Blob
import mimetypes
from dotenv import load_dotenv
from logger import logger
 
load_dotenv()
 
 
class LLMClient:
    """
    A simple chat completion client for models.
    """
    
    def __init__(self, openai_api_key = None, gemini_api_key = None, openrouter_api_key = None, provider = 'openai'):
        """
        Initialize the LLM client with the provided API key or from environment.
        
        Args:
            openai_api_key (str, optional): OpenAI API key. If not provided,
                                          will be obtained from configuration or environment.
        """
        self.provider = provider.lower()
        self.openai_api_key = openai_api_key or os.getenv("OPENAI_API_KEY")
        self.gemini_api_key = gemini_api_key or os.getenv("GEMINI_API_KEY")
        self.openrouter_api_key = openrouter_api_key or os.getenv("OPENROUTER_API_KEY")
        self.openrouter_base_url = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
        self.openrouter_model = os.getenv("OPENROUTER_MODEL", "meta-llama/llama-4-maverick")
        self.client = None

        print(self.openai_api_key)
        self._initialize_client()
        
    def _initialize_client(self):
        """Initialize the OpenAI, Gemini, or OpenRouter client with the API key."""
        if self.provider == 'openai':
            if not self.openai_api_key:
                raise ValueError("set OPENAI_API_KEY as a environment variable or pass it as an argument.")
            self.client = OpenAI(api_key = self.openai_api_key)
        elif self.provider == 'gemini':
            if not self.gemini_api_key:
                raise ValueError("set GEMINI_API_KEY as a environment variable or pass it as an argument.")
            self.client = genai.Client(api_key = self.gemini_api_key)
        elif self.provider == 'openrouter':
            if not self.openrouter_api_key:
                raise ValueError("set OPENROUTER_API_KEY as a environment variable.")
            self.client = OpenAI(base_url=self.openrouter_base_url, api_key=self.openrouter_api_key)
        else:
            raise ValueError(f"Unsupported provider {self.provider} provided. Use 'openai', 'gemini', or 'openrouter'.")
 
    def _openai_chat_completion(
        self,
        messages,
        model_name="gpt-5-nano",
        json_mode=False,
        temperature=0.7,
        pydantic_model=None,
        reasoning_effort="minimal"  # <-- make configurable
    ):
        # --- MODIFICATION START ---
        is_gpt5_variant = model_name.lower().startswith("gpt-5")

        if is_gpt5_variant:
            # Only valid for chat.completions.create
            chat_params = {"reasoning_effort": reasoning_effort}
            parse_params = {}  # responses.parse does not accept reasoning_effort
        else:
            chat_params = {"temperature": temperature}
            parse_params = {"temperature": temperature}
        # --- MODIFICATION END ---

        if json_mode and pydantic_model is not None:
            # responses.parse doesn't accept reasoning_effort
            final_params = {
                "model": model_name,
                "input": messages,
                "text_format": pydantic_model,
                "top_p": 1,
                **parse_params,
            }
            response = self.client.responses.parse(**final_params)
            return response.output_parsed, response

        elif json_mode:
            response_format = {"type": "json_object"}
            final_params = {
                "model": model_name,
                "messages": messages,
                "response_format": response_format,
                "top_p": 1,
                "frequency_penalty": 0,
                "presence_penalty": 0,
                **chat_params,
            }
            response = self.client.chat.completions.create(**final_params)
            return json.loads(response.choices[0].message.content), response

        else:
            final_params = {
                "model": model_name,
                "messages": messages,
                "top_p": 1,
                "frequency_penalty": 0,
                "presence_penalty": 0,
                **chat_params,
            }
            response = self.client.chat.completions.create(**final_params)
            return response.choices[0].message.content, response
    
    def _gemini_chat_completion(self, prompt_text, image_paths = None, model_name = "gemini-1.5-pro", temperature=0.7, pydantic_model = None):
        model_to_use = "gemini-1.5-flash-latest" if image_paths else model_name
        parts = [prompt_text]
 
        if image_paths:
            if isinstance(image_paths, str):
                image_paths = [image_paths]
 
            for img_path in image_paths:
                mime_type, _ = mimetypes.guess_type(img_path)
                if mime_type is None:
                    mime_type = "image/jpg"
 
                with open(img_path, "rb") as img_file:
                    image_part = Part(inline_data = Blob(mime_type = mime_type,
                                                       data = img_file.read()))
                    parts.append(image_part)
 
        config_dict = {"temperature": temperature}
 
        if pydantic_model and pydantic_model is not str:
            config_dict["response_schema"] = pydantic_model
            config_dict["response_mime_type"] = "application/json"
 
        response = self.client.models.generate_content(
            model=f'models/{model_to_use}',
            contents=parts,
            config=config_dict,
        )
        return json.loads(response.text), response
 
    def ask(
        self,
        query,
        system_prompt=None,
        image_paths=None,
        model_name=None,
        json_mode=False,
        temperature=0.7,
        pydantic_model=None,
    ):
        """
        Simple completion method that takes a query and optional system prompt.
        
        Args:
            query (str): The user's query or message.
            system_prompt (str, optional): System message to guide the model's behavior.
            model_name (str): OpenAI model name to use.
            json_mode (bool): If True, attempts to parse the assistant's response as JSON or use structured output.
            temperature (float): Controls randomness. Lower values make responses more deterministic.
            pydantic_model (BaseModel, optional): Pydantic model for structured outputs.
        
        Returns:
            Union[str, dict]: The model's response, parsed as JSON or validated object if json_mode=True.
        """
 
        def extract_tokens(response):
            usage = getattr(response, 'usage', None)
            if usage:                                   # openai and hopefully for openrouter
                input_tokens = getattr(usage, 'input_tokens', None)
                output_tokens = getattr(usage, 'output_tokens', None)
 
                if input_tokens is not None and output_tokens is not None:
                    return input_tokens, output_tokens
                prompt_tokens = getattr(usage, 'prompt_tokens', None)
                completion_tokens = getattr(usage, 'completion_tokens', None)
 
                if prompt_tokens is not None and completion_tokens is not None:
                    return prompt_tokens, completion_tokens
 
            if hasattr(response, 'usage_metadata'):     # for gemini responses
                meta = getattr(response, 'usage_metadata')
                prompt_tokens = getattr(meta, 'prompt_token_count', None)
                completion_tokens = getattr(meta, 'candidates_token_count', None)
                return prompt_tokens, completion_tokens
 
            return None, None
 
 
        if self.provider == 'openai':     # openai models  # no need for validating the response, functionality is built in
            model_name = model_name or "gpt-5-nano"
            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            if image_paths:
                if isinstance(image_paths, str):
                    image_paths = [image_paths]
                user_content = []
                if query:
                    user_content.append({"type": "input_text", "text": query})
                for path in image_paths:
                    with open(path, "rb") as image_file:
                        image_base64 = base64.b64encode(image_file.read()).decode("utf-8")
                    user_content.append(
                        {
                            "type": "input_image",
                            "image_url": f"data:image/jpeg;base64,{image_base64}"
                        }
                    )
                messages.append({"role": "user", "content": user_content})
            else:
                messages.append({"role": "user", "content": [{"type": "text", "text": query}]})
            result, response = self._openai_chat_completion(messages, model_name, json_mode, temperature, pydantic_model)
            input_tokens, output_tokens = extract_tokens(response)
            return {"content": result, "response": response, "input_tokens": input_tokens, "output_tokens": output_tokens, "model_name": model_name}
        
 
        elif self.provider == 'gemini':     # google shit  # no need for validating the response, functionality is built in
            if not pydantic_model:
                raise ValueError("Pydantic Model for validation must be provided for Gemini model responses.")
            model_name = model_name or "gemini-1.5-flash-latest"
            model_used = "gemini-1.5-flash-latest" if image_paths else model_name
            # For Gemini, append schema to prompt if pydantic_model is provided
            full_prompt = f"[Instruction]: {system_prompt}\n\n[Query]: {query}" if system_prompt else query
            result, response = self._gemini_chat_completion(full_prompt, image_paths=image_paths, model_name=model_name, temperature=temperature, pydantic_model=pydantic_model)
            validated = pydantic_model.model_validate(result)
            input_tokens, output_tokens = extract_tokens(response)
            return {"content": validated, "response": response, "input_tokens": input_tokens, "output_tokens": output_tokens, "model_name": model_used}
        
 
        elif self.provider == 'openrouter':     # llama and other models  # need to validate the response, MUST BE DONE MANUALLY
            model_name = model_name or self.openrouter_model
            messages = []
            schema_json = None
            if pydantic_model:
                try:
                    schema_json = json.dumps(pydantic_model.model_json_schema(), indent=2)      # schema from the pydantic model directly
                except Exception:
                    schema_json = None
            if system_prompt:
                sys_msg = system_prompt
                if schema_json:
                    sys_msg += f"\n\n[JSON Schema]: {schema_json}"
                messages.append({"role": "system", "content": sys_msg})
 
            user_content = []
            if image_paths:
                if isinstance(image_paths, str):
                    image_paths = [image_paths]
                if query:
                    user_content.append({"type": "text", "text": query})
                for path in image_paths:
                    with open(path, "rb") as image_file:
                        image_base64 = base64.b64encode(image_file.read()).decode("utf-8")
                    user_content.append({"type": "image_url", "image_url": f"data:image/jpeg;base64,{image_base64}"})
                messages.append({"role": "user", "content": user_content})
            else:
                user_content = [{"type": "text", "text": query}]
                if schema_json and not system_prompt:
                    user_content.append({"type": "text", "text": f"[JSON Schema]: {schema_json}"})
                messages.append({"role": "user", "content": user_content})
 
 
            if json_mode:
                response_format = {"type": "json_object"}
                response = self.client.chat.completions.create(
                    model=model_name,
                    messages=messages,
                    response_format=response_format,
                    temperature=temperature,
                )
                content = response.choices[0].message.content
                if not content:
                    raise ValueError("OpenRouter returned an empty or malformed response (no content).")
                result = json.loads(content)
                if pydantic_model:
                    validated = pydantic_model.model_validate(result)
                    input_tokens, output_tokens = extract_tokens(response)
                    return {"content": validated, "response": response, "input_tokens": input_tokens, "output_tokens": output_tokens, "model_name": model_name}
                else:
                    input_tokens, output_tokens = extract_tokens(response)
                    return {"content": result, "response": response, "input_tokens": input_tokens, "output_tokens": output_tokens, "model_name": model_name}
            else:
                response = self.client.chat.completions.create(
                    model=model_name,
                    messages=messages,
                    temperature=temperature,
                )
                result = response.choices[0].message.content
                input_tokens, output_tokens = extract_tokens(response)
                return {"content": result, "response": response, "input_tokens": input_tokens, "output_tokens": output_tokens, "model_name": model_name}
