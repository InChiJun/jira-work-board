# jira-board (CJ Work Board) — toolbox project Makefile. Standalone: `make -C jira-board <target>`.
# See the toolbox contract; every path below can be overridden via env or make var.
PROJ    := jira-board
DAEMON  := jira-board
CLI     := cjboard
SKILLS  := jira-board

TOOLBOX_SHARE  ?= $(HOME)/.local/share/toolbox
TOOLBOX_STATE  ?= $(HOME)/.local/state/toolbox
TOOLBOX_CONFIG ?= $(HOME)/.config/toolbox
BIN_DIR        ?= $(HOME)/.local/bin
SKILLS_DIR     ?= $(HOME)/.claude/skills
# Daemon settings, written into the supervisor program's environment= at install time and saved to
# $(SETTINGS) (KEY=VALUE lines). Precedence: command line / env > saved file > defaults below, so a later
# plain `make install` / root `make update` keeps what was installed before.
SETTINGS     := $(TOOLBOX_CONFIG)/$(PROJ).env
SETTING_VARS := CJBOARD_HOST CJBOARD_PORT CJBOARD_AUTO_REFRESH CJBOARD_ALLOW_HOSTS
$(foreach v,$(SETTING_VARS),$(if $(filter undefined,$(origin $(v))),\
  $(eval _saved := $(shell sed -n 's/^$(v)=//p' "$(SETTINGS)" 2>/dev/null | tail -n 1))\
  $(if $(_saved),$(eval $(v) := $$(_saved)))))
CJBOARD_HOST         ?= 0.0.0.0
CJBOARD_PORT         ?= 8790
CJBOARD_AUTO_REFRESH ?= 3600
# Host header names accepted (space/comma separated); empty = this host's IPv4s + short hostname + localhost
CJBOARD_ALLOW_HOSTS  ?=
comma := ,
ALLOW_HOSTS := $(strip $(subst $(comma), ,$(CJBOARD_ALLOW_HOSTS)))
N      ?= 100
FOLLOW ?= 1
PURGE  ?= 0
KEEP_RELEASES ?= 3

SRC      := $(patsubst %/,%,$(dir $(abspath $(lastword $(MAKEFILE_LIST)))))
INST     := $(TOOLBOX_SHARE)/$(PROJ)
DATA_DIR := $(INST)/data
LEGACY_DATA ?= $(SRC)/data
SUPCONF  := $(TOOLBOX_CONFIG)/supervisord.conf
PROGCONF := $(TOOLBOX_CONFIG)/supervisor.d/$(PROJ).conf
LOGDIR   := $(TOOLBOX_STATE)/logs
LOG      := $(LOGDIR)/$(PROJ).log
CTL      := supervisorctl -c $(SUPCONF)

SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.ONESHELL:
.PHONY: help install uninstall status up down restart logs ps test info migrate-data

# daemon_state: RUNNING|STOPPED|FATAL|...|none (program unknown)|no-supervisor
define DAEMON_STATE
daemon_state() {
  [ -f "$(SUPCONF)" ] || { echo no-supervisor; return; }
  local out; out=$$($(CTL) status $(DAEMON) 2>&1) || true
  case "$$out" in
    *"no such process"*|*"no such group"*|*ERROR*) echo none ;;
    *refused*|*"no such file"*|*"not running"*|*"Error:"*|"") echo no-supervisor ;;
    *) echo "$$out" | awk '{print $$2; exit}' ;;
  esac
}
endef

# port_check: refuse when CJBOARD_PORT is listened on by a process that is not our supervisor program
# (e.g. the legacy cj-board) - supervisor would otherwise just go into BACKOFF.
define PORT_CHECK
port_check() {
  local port=$(CJBOARD_PORT) lines ours="" pid p
  lines=$$(ss -Hltnp "sport = :$$port" 2>/dev/null) || return 0
  [ -n "$$lines" ] || return 0
  [ -f "$(SUPCONF)" ] && ours=$$($(CTL) pid $(DAEMON) 2>/dev/null | grep -xE '[1-9][0-9]*' || true)
  for pid in $$(echo "$$lines" | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u); do
    p=$$pid  # ours if the listener is our program or one of its descendants
    while [ -n "$$ours" ] && [ "$$p" -gt 1 ] && [ "$$p" != "$$ours" ]; do
      p=$$(sed 's/.*) //' /proc/$$p/stat 2>/dev/null | awk '{print $$2}'); case "$$p" in ''|*[!0-9]*) p=1 ;; esac
    done
    [ -n "$$ours" ] && [ "$$p" = "$$ours" ] && return 0
  done
  echo "$(PROJ): ERROR port $$port in use by another process (legacy cj-board?) - stop it first" >&2
  echo "$$lines" | sed 's/^/  /' >&2
  return 1
}
endef

help:
	@echo "$(PROJ): make install|uninstall|status|up|down|restart|logs|ps|test|info|migrate-data"

info:
	@echo "name=$(PROJ)"
	echo "daemon=$(DAEMON)"
	echo "cli=$(CLI)"
	echo "skills=$(SKILLS)"

test:
	@python3 -m py_compile $(SRC)/server.py $(SRC)/stages.py $(SRC)/autopilot.py $(SRC)/agent.py
	python3 $(SRC)/test_stages.py
	python3 $(SRC)/test_autopilot.py
	python3 - $(SRC)/bin/$(CLI) <<-'EOF'
	import sys; compile(open(sys.argv[1]).read(), sys.argv[1], "exec")
	EOF
	bash -n $(SRC)/deploy/supervised.sh
	$(SRC)/bin/$(CLI) --help >/dev/null
	echo "$(PROJ): test ok"

status:
	@$(DAEMON_STATE)
	head=$$(git -C $(SRC) rev-parse --short HEAD 2>/dev/null || echo -)
	inst=$$( [ -f $(INST)/installed ] && cut -c1-7 $(INST)/installed || echo -)
	dirty=$$( [ -n "$$(git -C $(SRC) status --porcelain 2>/dev/null)" ] && echo yes || echo no)
	behind=$$(git -C $(SRC) rev-list --count HEAD..@{u} 2>/dev/null || echo '?')
	printf '%s\thead=%s\tinstalled=%s\tdirty=%s\tbehind=%s\tdaemon=%s\n' \
	  $(PROJ) "$$head" "$$inst" "$$dirty" "$$behind" "$$(daemon_state)"

migrate-data:
	@mkdir -p $(DATA_DIR)
	if [ -e $(DATA_DIR)/state.json ]; then
	  if [ -e $(LEGACY_DATA)/state.json ] && [ $(LEGACY_DATA)/state.json -nt $(DATA_DIR)/state.json ]; then
	    echo "WARNING: $(PROJ): $(LEGACY_DATA)/state.json is newer than $(DATA_DIR)/state.json - not overwritten; merge by hand if needed"
	  fi
	  exit 0
	fi
	[ -e $(LEGACY_DATA)/state.json ] || exit 0
	copied=""
	for f in state.json cache backups; do
	  [ -e $(LEGACY_DATA)/$$f ] || continue
	  [ -e $(DATA_DIR)/$$f ] && { echo "$(PROJ): migrate: $(DATA_DIR)/$$f exists, kept"; continue; }
	  cp -a $(LEGACY_DATA)/$$f $(DATA_DIR)/$$f
	  copied="$$copied $$f"
	done
	echo "$(PROJ): migrated data from $(LEGACY_DATA) -> $(DATA_DIR):$$copied"

install:
	@$(DAEMON_STATE)
	$(PORT_CHECK)
	port_check
	sha=$$(git -C $(SRC) rev-parse HEAD); short=$$(git -C $(SRC) rev-parse --short HEAD)
	ndirty=$$(git -C $(SRC) status --porcelain | wc -l)
	[ "$$ndirty" -eq 0 ] || echo "WARNING: $(PROJ): $$ndirty uncommitted file(s) not installed; installing committed HEAD $$short"
	prev=$$( [ -f $(INST)/installed ] && cut -d' ' -f1 $(INST)/installed || echo none)
	rel=$(INST)/releases/$$sha
	mkdir -p $(INST)/releases $(DATA_DIR) $(LOGDIR) $(BIN_DIR) $(SKILLS_DIR) $(TOOLBOX_CONFIG)/supervisor.d
	if [ ! -d $$rel ]; then
	  tmp=$$(mktemp -d $(INST)/releases/.tmp.XXXXXX)
	  git -C $(SRC) archive HEAD | tar -x -C $$tmp
	  echo $$short > $$tmp/VERSION
	  chmod 755 $$tmp
	  mv -T $$tmp $$rel
	fi
	ln -sfn releases/$$sha $(INST)/current.tmp && mv -T $(INST)/current.tmp $(INST)/current
	$(MAKE) -s --no-print-directory -f $(SRC)/Makefile migrate-data
	link() {  # link <target> <linkpath>: never clobber a real file/dir
	  if [ -e "$$2" ] && [ ! -L "$$2" ]; then echo "WARNING: $(PROJ): $$2 exists and is not a symlink - left alone"; return 0; fi
	  ln -sfn "$$1" "$$2"
	}
	link $(INST)/current/bin/$(CLI) $(BIN_DIR)/$(CLI)
	for s in $(SKILLS); do link $(INST)/current/skills/$$s $(SKILLS_DIR)/$$s; done
	conf=$$(mktemp $(TOOLBOX_CONFIG)/supervisor.d/.$(PROJ).XXXXXX)
	cat > $$conf <<-EOF
	; written by $(SRC)/Makefile (make install) - do not edit
	[program:$(DAEMON)]
	command=$(INST)/current/deploy/supervised.sh
	directory=$(INST)/current
	environment=CJBOARD_DATA_DIR="$(DATA_DIR)",CJBOARD_HOST="$(CJBOARD_HOST)",CJBOARD_PORT="$(CJBOARD_PORT)",CJBOARD_AUTO_REFRESH="$(CJBOARD_AUTO_REFRESH)",CJBOARD_ALLOW_HOSTS="$(ALLOW_HOSTS)",TOOLBOX_SHARE="$(TOOLBOX_SHARE)"
	autostart=true
	autorestart=true
	startsecs=3
	stopasgroup=true
	killasgroup=true
	stdout_logfile=$(LOG)
	redirect_stderr=true
	stdout_logfile_maxbytes=5MB
	stdout_logfile_backups=5
	EOF
	chmod 644 $$conf
	conf_changed=no
	cmp -s $$conf $(PROGCONF) && rm -f $$conf || { mv -f $$conf $(PROGCONF); conf_changed=yes; }
	env=$$(mktemp $(TOOLBOX_CONFIG)/.$(PROJ).env.XXXXXX)
	printf '%s\n' "# $(PROJ) daemon settings saved by make install; edit, or override on the make command line" \
	  "CJBOARD_HOST=$(CJBOARD_HOST)" "CJBOARD_PORT=$(CJBOARD_PORT)" \
	  "CJBOARD_AUTO_REFRESH=$(CJBOARD_AUTO_REFRESH)" "CJBOARD_ALLOW_HOSTS=$(ALLOW_HOSTS)" > $$env
	chmod 644 $$env
	cmp -s $$env $(SETTINGS) && rm -f $$env || mv -f $$env $(SETTINGS)
	echo "$$sha $$(date -Iseconds)" > $(INST)/installed
	ls -1t $(INST)/releases | { grep -vx "$$sha" || true; } | tail -n +$(KEEP_RELEASES) | while read -r old; do rm -rf "$(INST)/releases/$$old"; done
	st=$$(daemon_state)
	if [ "$$st" != no-supervisor ]; then
	  [ "$$conf_changed" = yes ] && $(CTL) update $(DAEMON) >/dev/null || true
	  if [ "$$st" = RUNNING ] && [ "$$prev" != "$$sha" ]; then $(CTL) restart $(DAEMON) >/dev/null && echo "$(PROJ): daemon restarted"; fi
	fi
	echo "$(PROJ): installed $$short (was $${prev:0:7})"

uninstall:
	@$(DAEMON_STATE)
	st=$$(daemon_state)
	if [ "$$st" != no-supervisor ] && [ "$$st" != none ]; then $(CTL) stop $(DAEMON) >/dev/null || true; fi
	rm -f $(PROGCONF)
	[ "$$st" != no-supervisor ] && $(CTL) update >/dev/null 2>&1 || true
	unlink_ours() { [ -L "$$1" ] && case "$$(readlink "$$1")" in $(INST)/*) rm -f "$$1" ;; esac; return 0; }
	unlink_ours $(BIN_DIR)/$(CLI)
	for s in $(SKILLS); do unlink_ours $(SKILLS_DIR)/$$s; done
	rm -rf $(INST)/current $(INST)/releases $(INST)/installed
	if [ "$(PURGE)" = 1 ]; then rm -rf $(DATA_DIR); rmdir $(INST) 2>/dev/null || true; echo "$(PROJ): uninstalled (data purged)";
	else echo "$(PROJ): uninstalled (data kept in $(DATA_DIR))"; fi

up:
	@[ -f $(PROGCONF) ] || { echo "$(PROJ): not installed (no $(PROGCONF)); run make install" >&2; exit 1; }
	$(DAEMON_STATE)
	st=$$(daemon_state)
	if [ "$$st" = no-supervisor ]; then
	  [ -f $(SUPCONF) ] || { echo "$(PROJ): no $(SUPCONF); run the root 'make supervisor-config' first" >&2; exit 1; }
	  mkdir -p $(LOGDIR)
	  supervisord -c $(SUPCONF)
	  echo "NOTE: started a user-space supervisord (not reboot-persistent; boot service: root 'make boot-install')"
	  for i in $$(seq 50); do st=$$(daemon_state); [ "$$st" != no-supervisor ] && break; sleep 0.2; done
	fi
	$(PORT_CHECK)
	port_check
	$(CTL) update >/dev/null
	st=$$(daemon_state)
	[ "$$st" = RUNNING ] || [ "$$st" = STARTING ] || $(CTL) start $(DAEMON)
	$(CTL) status $(DAEMON) || true

down:
	@$(DAEMON_STATE)
	st=$$(daemon_state)
	case "$$st" in
	  no-supervisor|none) echo "$(PROJ): daemon not running ($$st)"; exit 0 ;;
	  STOPPED|EXITED|FATAL) echo "$(PROJ): already down"; exit 0 ;;
	esac
	$(CTL) stop $(DAEMON)

restart:
	@$(DAEMON_STATE)
	st=$$(daemon_state)
	case "$$st" in
	  no-supervisor|none) $(MAKE) -s --no-print-directory -f $(SRC)/Makefile up ;;
	  *) $(PORT_CHECK)
	     port_check
	     $(CTL) restart $(DAEMON) ;;
	esac

ps:
	@$(DAEMON_STATE)
	st=$$(daemon_state)
	case "$$st" in no-supervisor|none) echo "$(PROJ): $$st" ;; *) $(CTL) status $(DAEMON) || true ;; esac

logs:
	@[ -f $(LOG) ] || { echo "$(PROJ): no log yet ($(LOG))"; exit 0; }
	if [ "$(FOLLOW)" = 0 ]; then tail -n $(N) $(LOG); else tail -n $(N) -F $(LOG); fi
