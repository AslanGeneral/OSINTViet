import asyncio
from typing import List, Dict, Literal
import aiohttp
from pydantic import BaseModel

class SurveyResponse(BaseModel):
    agent_id: int
    will_cut_spending: bool
    cut_category: str  # e.g., 'Dining Out', 'Entertainment', 'Education', 'None'
    sentiment_score: float  # -1.0 (cực kỳ bi quan) đến 1.0 (lạc quan)
    # This module is a deterministic demo, not a live LLM survey.  Every
    # record carries the label so no caller can present it as observed data.
    data_source: Literal["mock"] = "mock"
    is_synthetic: bool = True

class MatraixSurveyRunner:
    def __init__(self, personas: List[Dict], max_concurrency: int = 25):
        self.personas = personas
        # Dùng Semaphore để giới hạn concurrency, không làm sập server
        self.semaphore = asyncio.Semaphore(max_concurrency)

    async def _query_agent(self, session: aiohttp.ClientSession, persona: Dict, macro_event: str) -> SurveyResponse:
        async with self.semaphore:
            prompt = (
                f"You are a household decision maker with characteristics: {persona}.\n"
                f"Macroeconomic shock: {macro_event}.\n"
                "How do you adjust monthly budget? Answer in JSON format: "
                "{'will_cut_spending': bool, 'cut_category': str, 'sentiment_score': float}"
            )
            
            # MOCK: deterministic rule, not an LLM survey.  Failures are never
            # converted into a neutral fake answer; the caller sees the error.
            await asyncio.sleep(0.01)  # Non-blocking mock latency

            is_sensitive = persona.get("price_sensitivity") == "High"
            return SurveyResponse(
                agent_id=persona["id"],
                will_cut_spending=is_sensitive,
                cut_category="Dining Out" if is_sensitive else "None",
                sentiment_score=-0.65 if is_sensitive else 0.1,
                data_source="mock",
                is_synthetic=True,
            )

    async def run_simulation(self, macro_event: str) -> List[SurveyResponse]:
        async with aiohttp.ClientSession() as session:
            tasks = [self._query_agent(session, p, macro_event) for p in self.personas]
            results = await asyncio.gather(*tasks)
            return results