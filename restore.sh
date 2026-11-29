#!/usr/bin/env bash
#
# mksddm restore — restore a snapshot created by install.sh.
#
#   ./restore.sh                     restore the original baseline
#   ./restore.sh --latest            restore the most recent action snapshot
#   ./restore.sh --list              list the baseline and snapshots
#   ./restore.sh --backup DIR        restore a specific snapshot
#   ./restore.sh --dry-run           show what would be restored
#
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

state_root="${XDG_STATE_HOME:-$HOME/.local/state}/mksddm/backups"

usage() {
    cat <<EOF
用法：$(basename -- "$0") [选项]

默认恢复 install.sh 第一次修改前建立的“原始基线”。
  --latest        改为恢复最近一次修改前的快照
  --list          列出原始基线和每次修改的快照
  --backup DIR    恢复指定备份（目录名或完整路径）
  --dry-run       只显示将恢复/删除哪些路径，不实际执行
  -y, --yes       不询问确认
  -h, --help      显示本帮助

没有原始基线时，多个完整快照会提示选择（回车＝最近一次）；非交互环境
或加 --yes 时默认最近一次。备份中的系统路径会通过 sudo 恢复。
EOF
}

die() { printf '错误：%s\n' "$*" >&2; exit 1; }

if ((EUID == 0)); then
    printf '请以桌面用户运行本脚本；需要 root 的路径会自动调用 sudo。\n' >&2
    exit 1
fi

sorted_backup_dirs() {
    find "$state_root" -mindepth 1 -maxdepth 1 -type d -printf '%T@\t%p\n' 2>/dev/null \
        | sort -n | cut -f2-
}

list_backups() {
    local dir label created status latest baseline marker found=0
    latest=$(readlink -f "$state_root/latest" 2>/dev/null || true)
    baseline=$(readlink -f "$state_root/baseline" 2>/dev/null || true)
    printf '备份目录：%s\n' "$state_root"
    if [[ ! -d $state_root ]]; then
        printf '  （还没有备份）\n'
        return 0
    fi
    while IFS= read -r dir; do
        [[ -n $dir ]] || continue
        label=$(cat "$dir/label.txt" 2>/dev/null || true)
        created=$(cat "$dir/created.txt" 2>/dev/null || true)
        if [[ -f $dir/status.txt ]]; then
            status=完整
        else
            status=未完成
        fi
        marker=""
        [[ -n $latest && $(readlink -f "$dir") == "$latest" ]] && marker+='  *最新*'
        [[ -n $baseline && $(readlink -f "$dir") == "$baseline" ]] && marker+='  *原始*'
        printf '  %s  %s  %s  %s%s\n' \
            "$(basename -- "$dir")" "${created:--}" "$status" "${label:--}" "$marker"
        found=1
    done < <(sorted_backup_dirs)
    ((found)) || printf '  （还没有备份）\n'
}

resolve_backup() {
    local arg="$1"
    if [[ -x $arg/restore.sh ]]; then
        printf '%s\n' "$arg"
    elif [[ -x $state_root/$arg/restore.sh ]]; then
        printf '%s\n' "$state_root/$arg"
    else
        die "找不到备份：$arg"
    fi
}

latest_backup() {
    local dir
    if [[ -x $state_root/latest/restore.sh ]]; then
        printf '%s\n' "$state_root/latest"
        return 0
    fi
    local -a complete=() all=()
    while IFS= read -r dir; do
        [[ -n $dir ]] || continue
        [[ -x $dir/restore.sh ]] || continue
        all+=("$dir")
        [[ -f $dir/status.txt ]] && complete+=("$dir")
    done < <(sorted_backup_dirs)
    if ((${#complete[@]} > 0)); then
        printf '%s\n' "${complete[$((${#complete[@]} - 1))]}"
    elif ((${#all[@]} > 0)); then
        printf '%s\n' "${all[$((${#all[@]} - 1))]}"
    else
        return 1
    fi
}

baseline_backup() {
    local dir="$state_root/baseline"
    if [[ -x $dir/restore.sh && -f $dir/status.txt ]]; then
        printf '%s\n' "$dir"
        return 0
    fi
    return 1
}

BACKUPS=()

collect_backups() {
    local dir
    BACKUPS=()
    while IFS= read -r dir; do
        [[ -n $dir ]] || continue
        [[ -x $dir/restore.sh ]] || continue
        [[ -f $dir/status.txt ]] || continue
        BACKUPS+=("$dir")
    done < <(sorted_backup_dirs)
}

choose_backup() {
    local i choice dir label created latest marker
    latest=$(readlink -f "$state_root/latest" 2>/dev/null || true)
    printf '可用的备份（按时间顺序）：\n' >&2
    for i in "${!BACKUPS[@]}"; do
        dir=${BACKUPS[$i]}
        label=$(cat "$dir/label.txt" 2>/dev/null || true)
        created=$(cat "$dir/created.txt" 2>/dev/null || true)
        marker=""
        [[ -n $latest && $(readlink -f "$dir") == "$latest" ]] && marker='  *最新*'
        printf '  %2d) %s  %s  %s%s\n' \
            "$((i + 1))" "${created:--}" "${label:--}" \
            "$(basename -- "$dir")" "$marker" >&2
    done
    while true; do
        printf '选择要恢复的备份 [1-%d，回车=%d（最新）]: ' \
            "${#BACKUPS[@]}" "${#BACKUPS[@]}" >&2
        read -r choice || choice=""
        [[ -z $choice ]] && choice=${#BACKUPS[@]}
        if [[ $choice =~ ^[0-9]+$ ]] && ((choice >= 1 && choice <= ${#BACKUPS[@]})); then
            printf '%s\n' "${BACKUPS[$((choice - 1))]}"
            return 0
        fi
        printf '请输入有效编号。\n' >&2
    done
}

target=""
passthrough=()
assume_yes=0
while (($#)); do
    case $1 in
        --list) list_backups; exit 0 ;;
        --backup)
            shift
            (($#)) || die "--backup 需要备份目录"
            target=$(resolve_backup "$1")
            ;;
        --backup=*) target=$(resolve_backup "${1#*=}") ;;
        --latest) target=$(latest_backup) || die "还没有备份；请先运行 install.sh。" ;;
        -y|--yes) assume_yes=1; passthrough+=("$1") ;;
        -n|--dry-run) passthrough+=("$1") ;;
        -h|--help) usage; exit 0 ;;
        *) die "未知参数：$1" ;;
    esac
    shift
done

if [[ -z $target ]]; then
    if baseline=$(baseline_backup); then
        target=$baseline
    else
        collect_backups
        if ((!assume_yes)) && [[ -t 0 ]] && ((${#BACKUPS[@]} > 1)); then
            target=$(choose_backup)
        else
            target=$(latest_backup) || die "还没有备份；请先运行 install.sh。"
        fi
    fi
fi

exec "$target/restore.sh" ${passthrough[@]+"${passthrough[@]}"}
