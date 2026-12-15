#!/bin/bash
# Shared helpers for mineru-ready entrypoints under bin/.
# Sourced by bin/mineru*, not intended to be executed directly.

mineru_resolve_project_dir() {
    local script_path="${1:?missing script path}"
    local link_dir link_target script_dir
    while [[ -L "$script_path" ]]; do
        link_dir="$(cd -- "$(dirname -- "$script_path")" && pwd -P)"
        link_target="$(readlink "$script_path")"
        if [[ "$link_target" == /* ]]; then
            script_path="$link_target"
        else
            script_path="$link_dir/$link_target"
        fi
    done
    script_dir="$(cd -- "$(dirname -- "$script_path")" && pwd -P)"
    cd -- "$script_dir/.." && pwd -P
}

mineru_active_venv_name() {
    local project_dir="${1:?missing project_dir}"
    local pointer_file="$project_dir/.mineru-venv"
    local venv_name=""
    if [[ -r "$pointer_file" ]]; then
        IFS= read -r venv_name < "$pointer_file" || true
        venv_name="${venv_name#"${venv_name%%[![:space:]]*}"}"
        venv_name="${venv_name%"${venv_name##*[![:space:]]}"}"
    fi
    if [[ -z "$venv_name" ]]; then
        venv_name=".venv"
    fi
    printf '%s\n' "$venv_name"
}

mineru_active_venv_dir() {
    local project_dir="${1:?missing project_dir}"
    local venv_name
    venv_name="$(mineru_active_venv_name "$project_dir")"
    if [[ "$venv_name" == /* ]]; then
        printf '%s\n' "$venv_name"
    else
        printf '%s/%s\n' "$project_dir" "$venv_name"
    fi
}

mineru_load_env() {
    local project_dir="${1:?missing project_dir}"
    if [[ ! -r "$project_dir/env.sh" ]]; then
        printf '%s\n' "MinerU 项目环境不完整：缺少可读的 $project_dir/env.sh。" >&2
        return 1
    fi
    # shellcheck disable=SC1091
    source "$project_dir/env.sh"
}

mineru_require_config() {
    local project_dir="${1:?missing project_dir}"
    local config_file="${MINERU_CONFIG:-$project_dir/config/config.yaml}"
    if [[ ! -r "$config_file" ]]; then
        printf '%s\n' "缺少本机配置文件：$config_file" >&2
        printf '%s\n' "请先运行 ./mineru-setup（或从 config/config.yaml.example 复制并设置 base_dir）。" >&2
        return 1
    fi
    if grep -q '/path/to/mineru/models' "$config_file" 2>/dev/null; then
        printf '%s\n' "配置文件仍包含占位路径 /path/to/mineru/models：$config_file" >&2
        printf '%s\n' "请将 base_dir 修改为 $project_dir/models 或运行 ./mineru-setup --force-config。" >&2
        return 1
    fi
}

mineru_require_local_guard() {
    local config_file="${MINERU_CONFIG:-}"
    if [[ "${MINERU_MODEL_SOURCE:-}" != "local" ]]; then
        printf '%s\n' "本地推理边界校验失败：MINERU_MODEL_SOURCE 必须为 local（当前：${MINERU_MODEL_SOURCE:-<未设置>}）。" >&2
        return 1
    fi
    if [[ -n "${MINERU_VLM_SERVER_URL:-}" || -n "${MINERU_REMOTE_URL:-}" ]]; then
        printf '%s\n' "本地推理边界校验失败：检测到远程推理环境变量（MINERU_VLM_SERVER_URL / MINERU_REMOTE_URL）。" >&2
        return 1
    fi
    if [[ -n "$config_file" && -r "$config_file" ]]; then
        if grep -Eq '^[[:space:]]*server_url[[:space:]]*:[[:space:]]*[^[:space:]#]+' "$config_file" 2>/dev/null; then
            printf '%s\n' "本地推理边界校验失败：$config_file 中配置了非空 server_url。" >&2
            return 1
        fi
    fi
}

mineru_require_bin() {
    local venv_dir="${1:?missing venv_dir}"
    local bin_name="${2:?missing bin_name}"
    local target="$venv_dir/bin/$bin_name"
    if [[ ! -x "$target" ]]; then
        printf '%s\n' "MinerU 虚拟环境不完整：找不到可执行文件 $target" >&2
        printf '%s\n' "请先运行 ./mineru-setup 完成环境初始化。" >&2
        return 1
    fi
}

mineru_ensure_runtime_dirs() {
    local project_dir="${1:?missing project_dir}"
    mkdir -p \
        "$project_dir/config" \
        "$project_dir/models" \
        "$project_dir/runtime" \
        "$project_dir/runtime/pids" \
        "$project_dir/cache/uv" \
        "$project_dir/cache/huggingface" \
        "$project_dir/cache/modelscope" \
        "$project_dir/cache/torch" \
        "$project_dir/cache/xdg" \
        "$project_dir/input" \
        "$project_dir/output" \
        "$project_dir/logs" \
        "$project_dir/logs/services"
}
