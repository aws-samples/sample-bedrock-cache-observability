#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'HELP'
Usage: scripts/deploy.sh [synth|diff|bootstrap|deploy|destroy] [options] [-- CDK options]

  --config FILE      Deployment JSON (defaults to existing-logging mode)
  --region REGION    Target AWS Region
  --profile PROFILE  AWS credential profile
  --stack-name NAME  Stack name (default: BedrockCacheMonitor)
  --help             Show this help

Install first: python -m pip install -e '.[dev,infra]'
Then install the pinned CLI: npm ci --prefix infra
Set CDK_PYTHON to override the repository's .venv/bin/python.
HELP
}

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
action=deploy
config_path=
stack_name=BedrockCacheMonitor
cdk_args=()
if [[ $# -gt 0 && "$1" != --* ]]; then
  action="$1"
  shift
fi
case "$action" in
  synth|diff|bootstrap|deploy|destroy) ;;
  *) usage >&2; exit 2 ;;
esac
while [[ $# -gt 0 ]]; do
  case "$1" in
    --help) usage; exit 0 ;;
    --config|--region|--profile|--stack-name)
      if [[ $# -lt 2 || "$2" == --* || -z "$2" ]]; then
        printf 'Missing value for %s\n' "$1" >&2
        exit 2
      fi
      case "$1" in
        --config) config_path="$2" ;;
        --region) export AWS_REGION="$2" AWS_DEFAULT_REGION="$2" ;;
        --profile) cdk_args+=(--profile "$2") ;;
        --stack-name) stack_name="$2" ;;
      esac
      shift 2
      ;;
    --) shift; cdk_args+=("$@"); break ;;
    *) printf 'Unknown option: %s\n' "$1" >&2; usage >&2; exit 2 ;;
  esac
done

cdk_python="${CDK_PYTHON:-$repo_root/.venv/bin/python}"
cdk_command="${CDK_CLI:-$repo_root/infra/node_modules/.bin/cdk}"
if ! command -v "$cdk_python" >/dev/null || ! command -v "$cdk_command" >/dev/null; then
  printf "Install .[infra] in .venv and run 'npm ci --prefix infra' first (see README).\n" >&2
  exit 1
fi
if [[ -n "$config_path" ]]; then
  config_path="$("$cdk_python" -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve())' "$config_path")"
  cdk_args+=(--context "config=$config_path")
fi
cd "$repo_root"
"$cdk_python" -c 'import importlib.util; assert importlib.util.find_spec("aws_cdk"), "Install .[infra] first"'
"$cdk_python" -c 'from infra.config import DeploymentConfig; import sys; DeploymentConfig.from_file(sys.argv[1]) if len(sys.argv) > 1 else DeploymentConfig()' ${config_path:+"$config_path"}
app_command="$("$cdk_python" -c 'import shlex, sys; print(shlex.quote(sys.executable))') -m infra.app"
exec "$cdk_command" "$action" --app "$app_command" --context "stack_name=$stack_name" "${cdk_args[@]}"
