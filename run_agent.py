"""
Driver script to run 2ndBrain with a local Llama router and file persistence.

Usage:
    export MODEL_PATH=/path/to/ggml-model.bin
    python run_agent.py --model $MODEL_PATH --directive "Create a hello world python file" --target hello.py

By default the script stages the file and asks for human approval before deploy.
Pass --auto-approve to auto-deploy (dangerous for production).
"""
import argparse
import asyncio
import os
from pathlib import Path

from 2ndbrain import SecondBrain  # the agent file you already have in repo
from adapters.llamacpp_router import LlamaCppRouter
from persistence.file_persistence import FilePersistence

async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", "-m", required=False, default=os.getenv("MODEL_PATH"), help="Path to local GGML model")
    parser.add_argument("--directive", "-d", required=True, help="Task directive for the agent")
    parser.add_argument("--target", "-t", required=True, help="Target relative path to write (e.g., src/app.py)")
    parser.add_argument("--no-research", action="store_true", help="Disable web research")
    parser.add_argument("--auto-approve", action="store_true", help="Auto-approve and deploy (unsafe)")
    args = parser.parse_args()

    if not args.model:
        print("Model path is required. Set --model or MODEL_PATH env var.")
        return

    # instantiate router and persistence
    router = LlamaCppRouter(model_path=args.model)
    persistence = FilePersistence()

    agent = SecondBrain(router=router, persistence=persistence)

    try:
        result = await agent.synthesize(args.directive, args.target, research_online=not args.no_research)
        print("Synthesize result:", result)
        if not result.success:
            print("Synthesis failed:", result.error)
            return

        print(f"Staged artifact at: {result.target_file_path}. Review before deploy.")
        if args.auto_approve:
            deploy = agent.human_approve_and_deploy(args.target, allow_override=True)
            print("Deploy result:", deploy)
        else:
            confirm = input("Approve deploy? (yes/NO): ").strip().lower()
            if confirm in ("y", "yes"):
                deploy = agent.human_approve_and_deploy(args.target, allow_override=False)
                print("Deploy result:", deploy)
            else:
                print("Deployment aborted by human.")
    finally:
        # best-effort close
        try:
            await agent.close()
        except Exception:
            pass

if __name__ == "__main__":
    asyncio.run(main())
