#!/usr/bin/env bash
# wirepod continuation — installer / first-run setup
# usage: curl -fsSL <repo>/deploy.sh | bash

set -euo pipefail

# never block on credential prompts for unavailable repositories
export GIT_TERMINAL_PROMPT=0

REPO_URL="${WIREPOD_REPO_URL:-https://github.com/ADSFAL-US/wirepod-continuation.git}"
PLUGIN_LIBRARY_URL="${WIREPOD_PLUGIN_LIBRARY_URL:-https://github.com/ADSFAL-US/wirepod-continuation-base-plugins-library.git}"
INSTALL_DIR="${WIREPOD_DIR:-$HOME/wirepod-continuation}"
NONINTERACTIVE=0

for arg in "$@"; do
  case "$arg" in
    -y|--yes) NONINTERACTIVE=1 ;;
    -h|--help)
      echo "Usage: deploy.sh [--yes]"
      echo "Environment: WIREPOD_DIR, WIREPOD_REPO_URL, WIREPOD_PLUGIN_LIBRARY_URL"
      exit 0
      ;;
    *)
      echo "Unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

c_bold='\033[1m'
c_dim='\033[2m'
c_green='\033[32m'
c_yellow='\033[33m'
c_red='\033[31m'
c_reset='\033[0m'

info() { echo -e "${c_dim}$*${c_reset}"; }
ok() { echo -e "${c_green}$*${c_reset}"; }
warn() { echo -e "${c_yellow}$*${c_reset}"; }
fail() { echo -e "${c_red}$*${c_reset}" >&2; }

ask() {
  local prompt="$1" default="${2:-n}" answer=""
  if [[ "$NONINTERACTIVE" -eq 1 ]]; then
    answer="$default"
  elif [[ -r /dev/tty ]]; then
    read -r -p "$prompt " answer < /dev/tty || true
    answer="${answer:-$default}"
  else
    read -r -p "$prompt " answer || true
    answer="${answer:-$default}"
  fi
  [[ "$answer" =~ ^([Yy]|[Дд]) ]]
}

echo -e ""
echo -e "${c_bold}wirepod continuation${c_reset} — первичная настройка"
echo -e ""

# --- prerequisites -----------------------------------------------------------
command -v git >/dev/null 2>&1 || { fail "git не найден. Установите git и повторите."; exit 1; }
command -v docker >/dev/null 2>&1 || { fail "docker не найден. Установите Docker и повторите."; exit 1; }
if ! docker info >/dev/null 2>&1; then
  fail "Docker daemon недоступен. Запустите Docker и повторите."
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  fail "docker compose v2 не найден (нужен плагин Compose)."
  exit 1
fi

# --- acquire repository ------------------------------------------------------
SCRIPT_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

PROJECT_DIR=""
if [[ -n "$SCRIPT_DIR" && -f "$SCRIPT_DIR/docker-compose.yml" && -f "$SCRIPT_DIR/core/Dockerfile" ]]; then
  PROJECT_DIR="$SCRIPT_DIR"
  info "Локальная копия репозитория: $PROJECT_DIR"
elif [[ -f "$INSTALL_DIR/docker-compose.yml" && -f "$INSTALL_DIR/core/Dockerfile" ]]; then
  PROJECT_DIR="$INSTALL_DIR"
  info "Используется существующая установка: $PROJECT_DIR"
  if [[ -d "$PROJECT_DIR/.git" ]]; then
    info "Обновление репозитория…"
    git -C "$PROJECT_DIR" pull --ff-only || warn "Не удалось обновить репозиторий — продолжаем с текущей версией."
  fi
else
  PROJECT_DIR="$INSTALL_DIR"
  info "Клонирование $REPO_URL → $PROJECT_DIR"
  if ! git clone --depth 1 -- "$REPO_URL" "$PROJECT_DIR"; then
    fail "Не удалось клонировать репозиторий: $REPO_URL"
    fail "Для локального запуска запустите deploy.sh из уже скачанной копии проекта."
    exit 1
  fi
fi

mkdir -p "$PROJECT_DIR/plugins" "$PROJECT_DIR/data"

# --- built-in plugins --------------------------------------------------------
PLUGIN_NAMES=(
  "wirepod-wui"
  "wirepod-mdns"
  "wirepod-agent-server"
  "wirepod-steering-wheel"
  "wirepod-grpc-adapter"
  "wirepod-openai-provider"
  "wirepod-lmstudio-provider"
  "wirepod-openrouter-provider"
  "wirepod-deepseek-provider"
  "wirepod-custom-hey-vector"
  "wirepod-sr"
  "wirepod-tts"
)
PLUGIN_DESCRIPTIONS=(
  "Веб-интерфейс управления (рекомендуется)"
  "mDNS, локальные домены и nginx-маршрутизация (host network)"
  "Агентная среда: tool calls, MCP"
  "Управление роботом: интенты, кнопки в WUI и инструменты агента"
  "gRPC-адаптер робота: интенты, аудио, фото, AudioFeed"
  "Провайдер OpenAI для agent-server"
  "Провайдер LM Studio для agent-server"
  "Провайдер OpenRouter для agent-server"
  "Провайдер DeepSeek для agent-server"
  "Кастомная кодовая фраза (tiny Vosk) через AudioFeed"
  "Распознавание речи: Whisper / Vosk"
  "Синтез речи Piper + post-FX под Vector"
)
PLUGIN_DEFAULTS=(1 1 1 1 1 0 0 0 0 0 0 0)

PLUGIN_LIBRARY_DIR=""
prepare_plugin_library() {
  if [[ -n "$PLUGIN_LIBRARY_DIR" ]]; then
    return 0
  fi
  local tmp
  tmp="$(mktemp -d)"
  info "Клонирование библиотеки плагинов $PLUGIN_LIBRARY_URL…"
  if ! git clone --depth 1 -- "$PLUGIN_LIBRARY_URL" "$tmp/lib" >/dev/null 2>&1; then
    rm -rf "$tmp" 2>/dev/null || true
    warn "Не удалось склонировать библиотеку плагинов: $PLUGIN_LIBRARY_URL"
    return 1
  fi
  PLUGIN_LIBRARY_DIR="$tmp/lib"
  return 0
}

install_plugin() {
  local name="$1" target="$PROJECT_DIR/plugins/$name"
  if [[ -d "$target" ]]; then
    ok "  ✓ $name уже установлен"
    return 0
  fi
  if ! prepare_plugin_library; then
    warn "  ! $name пропущен: библиотека плагинов недоступна"
    return 1
  fi
  local source="$PLUGIN_LIBRARY_DIR/$name"
  if [[ ! -d "$source" ]]; then
    warn "  ! $name пропущен: нет в библиотеке плагинов"
    return 1
  fi
  mkdir -p "$PROJECT_DIR/plugins"
  if cp -a "$source" "$target"; then
    ok "  ✓ $name установлен"
    return 0
  fi
  rm -rf "$target" 2>/dev/null || true
  warn "  ! $name пропущен: ошибка копирования"
  return 1
}

echo -e ""
echo -e "${c_bold}Встроенные плагины${c_reset}"
echo -e "${c_dim}Отметьте плагины, которые нужно установить. Позже их можно добавить через WUI.${c_reset}"

select_plugins=()
for i in "${!PLUGIN_NAMES[@]}"; do
  name="${PLUGIN_NAMES[$i]}"
  description="${PLUGIN_DESCRIPTIONS[$i]}"
  if [[ "${PLUGIN_DEFAULTS[$i]}" -eq 1 ]]; then
    suffix="[Д/n]"
  else
    suffix="[д/Н]"
  fi
  if ask "  Установить ${name} — ${description}? ${suffix}" "$([[ "${PLUGIN_DEFAULTS[$i]}" -eq 1 ]] && echo y || echo n)"; then
    select_plugins+=("$name")
  fi
done

echo -e ""
echo -e "${c_bold}Установка выбранных плагинов${c_reset}"
if [[ "${#select_plugins[@]}" -gt 0 ]]; then
  prepare_plugin_library || true
fi

INSTALL_QUEUE=()
QUEUE_SEEN=" "
enqueue_with_dependencies() {
  local name="$1" reason="${2:-user}" dep deps deps_file
  if [[ "$QUEUE_SEEN" == *" $name "* ]]; then
    return 0
  fi
  QUEUE_SEEN+="$name "
  if [[ -n "$PLUGIN_LIBRARY_DIR" ]]; then
    deps_file="$PLUGIN_LIBRARY_DIR/$name/dependencies.json"
    if [[ -f "$deps_file" ]]; then
      deps="$(tr -d '\r\n' < "$deps_file" | grep -o '"[a-z0-9][a-z0-9_-]*"' | tr -d '"' || true)"
      for dep in $deps; do
        if [[ "$reason" != "user" && ! -d "$PROJECT_DIR/plugins/$dep" ]]; then
          info "  + $dep будет установлен автоматически ($reason)"
        fi
        enqueue_with_dependencies "$dep" "зависимость для $name"
      done
    fi
  fi
  INSTALL_QUEUE+=("$name")
}

for name in "${select_plugins[@]}"; do
  enqueue_with_dependencies "$name" "user"
done
for name in "${INSTALL_QUEUE[@]}"; do
  install_plugin "$name" || true
done
if [[ -n "$PLUGIN_LIBRARY_DIR" ]]; then
  rm -rf "$(dirname "$PLUGIN_LIBRARY_DIR")" 2>/dev/null || true
fi

if [[ ! -d "$PROJECT_DIR/plugins/wirepod-wui" ]]; then
  warn "Плагин wirepod-wui отсутствует — WUI будет недоступен, пока вы не установите его вручную."
fi

# --- launch ------------------------------------------------------------------
echo -e ""
echo -e "${c_bold}Сборка и запуск ядра${c_reset}"
cd "$PROJECT_DIR"
docker compose up -d --build

echo -e ""
ok "Готово. Ядро и плагины запускаются."
echo -e ""
echo -e "${c_bold}Дальнейшие шаги${c_reset}"
echo -e "  1. Откройте ${c_bold}https://wirepod.local${c_reset} (домен панели настраивается в плагине wirepod-mdns)"
echo -e "     ${c_dim}Сертификат самоподписанный — примите предупреждение браузера.${c_reset}"
echo -e "  2. Откройте вкладку «Плагины» и настройте установленные плагины."
echo -e "  3. Вкладка «Роботы» — пошаговое подключение нового робота по BLE."
echo -e "  4. Логи ядра: ${c_dim}docker compose logs -f vectorpod-core${c_reset}"
echo -e ""
info "Первичная сборка плагинов выполняется ядром и может занять пару минут."
