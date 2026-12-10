import os
import time
from typing import Type, List, Dict, Any, Optional, Union
from pydantic import BaseModel, Field
from langchain.tools import BaseTool

from .optimizer.configs import BayBEOptimizerInput
from schemas.errors import ToolError
from schemas.tool_schemas import BORecommendationRequest, BORecommendationResult

from sable_runtime.baybe_engine import recommend_molecules, resolve_strategy


class BayBEOptimizerTool(BaseTool):
    """
    Legacy LangChain adapter for the shared BayBE recommendation engine.

    This tool sets up and runs a BayBE campaign based on specified targets,
    a search space of molecules (SMILES), and optional existing measurement data.
    It then recommends the next batch of molecules to evaluate according to the BO strategy.

    Requires the 'baybe' library to be installed.
    """
    name: str = "BayBEOptimizer"
    description: str = Field(default="Runs a Bayesian Optimization campaign using BayBE to recommend the next batch of molecules based on optimization targets, search space, and optional prior measurements. Returns a list of recommended molecule IDs.")
    args_schema: Type[BaseModel] = BayBEOptimizerInput

    def _run(
        self,
        targets: List[Any],
        batch_size: float,
        encoding: str = "MORDRED",
        search_space_id_column: Optional[str] = "Molecule_ID",
        measurement_data: Optional[Union[List[Dict[str, Any]], str]] = None,
        search_space: Optional[Dict[str, Any]] = None,
        optimizer_strategy: Optional[str] = None,
        normalize_targets: bool | None = None,
    ) -> Union[List[str], str]:
        try:
            started_at = time.perf_counter()
            strategy = resolve_strategy(targets, optimizer_strategy if optimizer_strategy is not None else
                                        (os.getenv("MULTI_OPT_TYPE") if len(targets) > 1 else None))
            results = recommend_molecules(
                targets=targets,
                batch_size=batch_size,
                encoding=encoding,
                search_space=search_space,
                search_space_id_column=search_space_id_column,
                measurement_data=measurement_data,
                optimizer_strategy=strategy,
                normalize_targets=normalize_targets,
            )
            if len(targets) > 1:
                print(f"Using multi-objective optimization with type: {strategy}")
            elapsed = time.perf_counter() - started_at
            print(f"BayBEOptimizerTool recommended {len(results)} molecules in {elapsed:.2f}s.")
            return results
        except Exception as e:
            return f"Error during Bayesian Optimization process: {e}"

    def recommend(self, request: BORecommendationRequest) -> BORecommendationResult:
        """Run BayBE through the shared optimizer request/result contract."""
        result = self._run(
            targets=request.targets,
            batch_size=request.batch_size,
            encoding=request.encoding,
            search_space_id_column=request.search_space_id_column,
            measurement_data=request.measurements,
            search_space=request.search_space,
            optimizer_strategy=request.optimizer_strategy,
        )
        if isinstance(result, str):
            raise ToolError(result, tool="baybe", code="OPTIMIZER_FAILED")

        return BORecommendationResult(
            recommended_ids=[str(molecule_id) for molecule_id in result],
            model_metrics={
                "measurement_count": len(request.measurements or []),
                "search_space_size": len(request.search_space),
            },
            metadata={
                "tool_id": "baybe",
                "encoding": request.encoding,
                "optimizer_strategy": resolve_strategy(
                    request.targets, request.optimizer_strategy if request.optimizer_strategy is not None else
                    (os.getenv("MULTI_OPT_TYPE") if len(request.targets) > 1 else None)),
            },
        )

    async def _arun(self, **kwargs):
        # This tool does not support async execution
        raise NotImplementedError("BayBEOptimizerTool does not support async")
