"""Exercise the configured Claude CLI and print its response metadata."""
import argparse

from claude_call import call_claude


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=("local", "sprite"), default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("prompt", nargs="?", default="Reply with the single word ready.")
    args = parser.parse_args()
    result = call_claude(args.prompt, target=args.target, dry_run=args.dry_run)
    if args.dry_run:
        return
    print("Answer:", result.get("result", ""))
    print("Session:", result.get("session_id", ""))
    print("Cost:", result.get("total_cost_usd", 0))
    print("Turns:", result.get("num_turns", 0))


if __name__ == "__main__":
    main()
