# Source this file in every new terminal before running MinerU.
if [ -n "${BASH_SOURCE[0]:-}" ]; then
    _mineru_env_script="${BASH_SOURCE[0]}"
elif [ -n "${ZSH_VERSION:-}" ]; then
    _mineru_env_script="${(%):-%x}"
else
    _mineru_env_script="$0"
fi

_mineru_project_dir="$(cd -- "$(dirname -- "$_mineru_env_script")" && pwd -P)"
unset _mineru_env_script

export MINERU_HOME="$_mineru_project_dir/runtime"
export MINERU_CONFIG="$_mineru_project_dir/config/config.yaml"
export MINERU_MODEL_SOURCE=local
export MINERU_MODEL_SMALL_BACKEND=torch
export MINERU_MODEL_VLM_ENGINE=llama-cpp
export UV_CACHE_DIR="$_mineru_project_dir/cache/uv"
export HF_HOME="$_mineru_project_dir/cache/huggingface"
export MODELSCOPE_CACHE="$_mineru_project_dir/cache/modelscope"
export TORCH_HOME="$_mineru_project_dir/cache/torch"
export XDG_CACHE_HOME="$_mineru_project_dir/cache/xdg"
export MODELSCOPE_HOME="$_mineru_project_dir/runtime/modelscope-sdk"

unset _mineru_project_dir
