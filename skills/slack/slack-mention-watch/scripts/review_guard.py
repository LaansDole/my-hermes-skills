#!/usr/bin/env python3
"""Read-only guard in front of git and gh for review sessions.

review_spawn.py puts two wrappers, `git` and `gh`, first on the agent's PATH. They run
    review_guard.py '{"tool": "git", "real": "/usr/bin/git", "env": {...}}' <arguments>
which checks the agent's arguments and then becomes the real program, or refuses (exit code 1).

- Only the subcommands in GIT and GH run. Everything else is refused, aliases and extensions too.
- Every argument that starts with "-" must be on the list of its subcommand, word for word: also
  a value, also after `--`. Unknown, shortened and combined options are refused. So the guard never
  has to guess how git or gh would read an argument.
- The real program gets a short list of environment variables. HOME and PATH are those of the
  launch, not of the call.
- Git runs with every setting switched off through which a repository's own config can name a
  command. ssh and credential helpers come from the user's own config only.

An argument check, not a sandbox: a program called by its full path does not come through here.
"""
import json
import os
import re
import shlex
import signal
import subprocess
import sys


class Refused(Exception):
    pass


def options(text):
    """Regex for one argument from a list of words: `--x` that word, `--x=` with any value,
    `~re` a regex."""
    return re.compile("|".join(
        w[1:] if w[0] == "~" else re.escape(w) + (".*" if w.endswith("=") else "")
        for w in text.split()), re.S)


# git ------------------------------------------------------------------------

# Left out on purpose. Write a file: --output. Run a program: --ext-diff, --textconv, --filters,
# -O/--open-files-in-pager, --upload-pack, --show-signature, --remerge-diff (merge drivers),
# --submodule=diff and `status -v` (their diffs ignore the flags below).
DIFF = """-- -p -u --patch -s --no-patch --raw --stat --stat= --numstat --shortstat --compact-summary
    --summary --dirstat --name-only --name-status --check --full-index --binary --abbrev --abbrev=
    --color --color= --no-color --color-words --word-diff --word-diff= --word-diff-regex= --minimal
    --patience --histogram --diff-algorithm= --no-renames --find-renames --find-renames=
    --find-copies --find-copies-harder --diff-filter= -R -a --text -b -w -z -W --function-context
    --ignore-space-at-eol --ignore-space-change --ignore-all-space --ignore-blank-lines
    --ignore-cr-at-eol --inter-hunk-context= --unified= --exit-code --quiet --relative --relative=
    --no-prefix --pickaxe-regex --pickaxe-all --no-ext-diff --no-textconv --cc -c -m
    -S -G ~-[SG].+ ~-U\\d+ ~-[MC]\\d*%?"""
LOG = DIFF + """ --oneline --graph --all --branches --branches= --remotes --remotes= --tags --tags=
    --glob= --exclude= --format= --pretty --pretty= --abbrev-commit --no-abbrev-commit --decorate
    --decorate= --no-decorate --date= --since --since= --until --until= --after --after= --before
    --before= --author --author= --committer= --grep --grep= --invert-grep --all-match -i
    --regexp-ignore-case -E --extended-regexp -F --fixed-strings -P --perl-regexp -n ~-n?\\d+
    --max-count --max-count= --skip --skip= --reverse --merges --no-merges --min-parents=
    --max-parents= --first-parent --topo-order --date-order --author-date-order --follow
    --left-right --left-only --right-only --cherry-pick --cherry-mark --cherry --ancestry-path
    --boundary --not --no-walk --simplify-by-decoration --full-history --source --parents
    --children --show-pulls --notes --no-notes -g --walk-reflogs -L ~-L.+"""
NO_DRIVERS = ("--no-ext-diff", "--no-textconv")
# subcommand -> (its options, options the guard adds)
GIT = {name: (options(text), added) for name, text, added in (
    ("diff", DIFF + " --cached --staged --merge-base",
     (*NO_DRIVERS, "--ignore-submodules=dirty")),
    ("log", LOG, NO_DRIVERS),
    ("show", LOG, NO_DRIVERS),
    ("status", """-- --short --branch --long --porcelain --porcelain= --untracked-files
        --untracked-files= --ignored --ignored= --renames --no-renames --ahead-behind
        --no-ahead-behind --show-stash ~-[sbz]+ ~-[sbz]*u(no|normal|all)?""",
     ("--ignore-submodules=dirty",)),
    ("blame", """-- -L ~-L.+ ~-[lsefnpwtcb]+ ~-[MC]\\d* --root --porcelain --line-porcelain
        --incremental --show-name --show-number --show-email --show-stats --date= --since=
        --abbrev= --first-parent --reverse --ignore-rev= --no-progress""", ("--no-textconv",)),
    ("grep", """-- -e ~-[ivwhHEGPFnlLczrqWaIop]+e? ~-[ivwhHEGPFnlLczrqWaIop]*[ABCm]\\d* ~-\\d+
        --ignore-case --invert-match --word-regexp --text --full-name --extended-regexp
        --basic-regexp --perl-regexp --fixed-strings --line-number --column --files-with-matches
        --name-only --files-without-match --count --color= --no-color --break --heading
        --show-function --function-context --context= --after-context= --before-context=
        --max-count= --max-depth= --and --or --not --all-match --quiet --untracked --cached
        --exclude-standard --null --only-matching""", ("--no-textconv",)),
    ("fetch", "-q --quiet -v --verbose --progress --no-progress --no-tags --dry-run",
     ("--no-tags", "--no-prune", "--no-prune-tags", "--no-recurse-submodules",
      "--upload-pack=git-upload-pack")),
    ("rev-parse", """-- --verify -q --quiet --short --short= --abbrev-ref --symbolic
        --symbolic-full-name --all --branches --remotes --tags --show-toplevel --show-prefix
        --show-cdup --git-dir --absolute-git-dir --git-common-dir --is-inside-work-tree
        --is-inside-git-dir --is-bare-repository --is-shallow-repository""", ()),
    ("merge-base", "-a --all --octopus --independent --is-ancestor --fork-point", ()),
    ("ls-files", """-- ~-[cdmoistuvkz]+ -x --exclude= --cached --deleted --modified --others
        --ignored --stage --unmerged --exclude-standard --directory --full-name --error-unmatch
        --eol --abbrev=""", ()),
    ("ls-tree", """-- ~-[rdtlz]+ --name-only --name-status --long --full-name --full-tree
        --object-only --abbrev --abbrev= --format=""", ()),
    ("cat-file", "-t -s -p -e", ()),
    ("branch", """-a --all -r --remotes -l --list -v -vv ~-[ar]vv? --verbose --show-current
        --no-color --contains --contains= --no-contains --no-contains= --merged --merged=
        --no-merged --no-merged= --points-at --points-at= --sort= --format=""", ()),
    ("remote", "-v --verbose --all --push", ()),
)}
# The one `-c` allowed: `go build` stamps binaries with a `git log` that starts with it, and fails
# when that is refused. It only switches off what SAFE switches off anyway.
GO_SETTING = "log.showsignature=false"
BRANCH_FILTER = re.compile("--(list|(contains|no-contains|merged|no-merged|points-at)(=.*)?)", re.S)

# Settings that make a read-only git run a command, write or change more than asked. The names with
# a free part (filter.<name>, hook.<name>, credential.<url>) are in overrides().
SAFE = ("core.hooksPath=/dev/null", "core.fsmonitor=", "core.alternateRefsCommand=true",
        "gpg.program=/dev/null", "gpg.openpgp.program=/dev/null", "gpg.x509.program=/dev/null",
        "gpg.ssh.program=/dev/null", "log.showSignature=false", "log.diffMerges=separate",
        "status.submoduleSummary=false", "diff.submodule=short", "submodule.recurse=false",
        "gc.auto=0", "maintenance.auto=false")
OWN = ("system", "global", "unknown")  # config of the user; "unknown": the one Apple's git ships


def settings(real, top, env):
    """Git's config here as [(scope, key, value)], read without running anything it names."""
    r = subprocess.run([real, *top, "--no-pager", "config", "--list", "-z", "--show-scope"],
                       env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    if r.returncode:
        raise Refused("its config cannot be read; git 2.26 or newer is needed")
    parts = os.fsdecode(r.stdout).split("\0")
    return [(scope, *(entry.partition("\n")[::2])) for scope, entry in zip(parts[::2], parts[1::2])]


def overrides(cfg, env):
    """`-c` settings for SAFE and for the commands named in cfg; sets the ssh command in env."""
    out, helpers, foreign = list(SAFE), [], False
    env["GIT_SSH_COMMAND"] = "ssh"
    for scope, key, value in cfg:
        section, _, rest = key.partition(".")
        name, _, last = rest.rpartition(".")
        own = scope in OWN
        if section in ("filter", "hook") and name:
            if "=" in name:  # `-c` would cut the name there
                raise Refused(f"cannot switch off the setting {key}")
            out += ([f"filter.{name}.{k}=" for k in ("clean", "smudge", "process")]
                    + [f"filter.{name}.required=false"] if section == "filter" else
                    [f"hook.{name}.command=true", f"hook.{name}.enabled=false"])
        elif key == "core.sshcommand" and own:
            env["GIT_SSH_COMMAND"] = value or "ssh"
        elif section == "credential" and last == "helper":
            foreign = foreign or not own
            if own and "=" not in key:
                helpers.append(f"{key}={value}")
        elif section == "http" and last == "savecookies" and not own:
            raise Refused(f"the setting {key} of this repository writes a file")
    if foreign:  # an empty value forgets all helpers so far
        out += ["credential.helper=", *helpers]
    return [w for s in dict.fromkeys(out) for w in ("-c", s)]


def fetch(words, cfg):
    """Check a fetch: a configured remote and refs without a destination. Extra options."""
    remotes = {k[len("remote."):-len(".url")] for _, k, _ in cfg
               if k.startswith("remote.") and k.endswith(".url")}
    if words and words[0] not in remotes:
        raise Refused("fetch only from a remote of this clone, by its name")
    for ref in words[1:]:
        if ":" in ref or ref[0:1] in ("+", "^", "") or ref == "tag":
            raise Refused("fetch a ref without a destination: git fetch origin pull/<n>/head")
    # a mirror's own refspec would move local branches or tags
    if any(k.startswith("remote.") and k.endswith(".fetch") and ":" in v
           and not v.split(":", 1)[1].startswith(("refs/remotes/", "refs/pull/")) for _, k, v in cfg):
        if not words[1:]:
            raise Refused("this clone's fetch setting changes local branches; name the ref: "
                          "git fetch origin pull/<n>/head")
        return ("--refmap=",)
    return ()


def git(real, args, env):
    """The arguments for the real git, or Refused."""
    if args == ["--version"]:
        return args
    i = 0
    while args[i:] and args[i].startswith("-"):
        if args[i] == "-C" and args[i + 1:] and not args[i + 1].startswith("-"):
            i += 1
        elif args[i] == "-c" and args[i + 1:i + 2] == [GO_SETTING]:
            i += 1
        elif args[i] != "--no-pager":
            raise Refused(f"{args[i]} before the subcommand is not allowed")
        i += 1
    top, cmd, rest = args[:i], "".join(args[i:i + 1]), args[i + 1:]
    if cmd not in GIT:
        raise Refused("allowed: " + ", ".join(sorted(GIT)))
    allowed, added = GIT[cmd]
    words = check(allowed, rest)
    if cmd == "branch" and words and not any(BRANCH_FILTER.fullmatch(a) for a in rest):
        raise Refused("branch only lists; use --list <pattern>")
    if cmd == "remote" and words and words[0] != "get-url":
        raise Refused("remote only lists; allowed: -v, get-url")
    cfg = settings(real, top, env)
    safe = overrides(cfg, env)
    if cmd == "fetch":
        added += fetch(words, cfg)
    return [*top, "--no-pager", *safe, cmd, *added, *rest]


# gh -------------------------------------------------------------------------

REPO = " -R ~-R.+ --repo --repo="
JSON = " --help --json --json= -q --jq --jq= -t --template --template="
LIST = JSON + """ -L ~-L\\d+ --limit --limit= -s --state --state= -A --author --author= -a --assignee
    --assignee= -l --label --label="""
FIND = REPO + LIST + """ --owner --owner= --sort --sort= --order --order= --match --match= --merged
    --merged-at --merged-at= --created --created= --updated --updated= --base --base= --head
    --head= --review --review= --involves --involves= --mentions --mentions="""
# Left out on purpose: -w/--web (starts a browser), --watch, everything that writes.
GH = {name: options(text) for name, text in (
    ("pr view", REPO + JSON + " -c --comments"),
    ("pr diff", REPO + " --help --name-only --patch --color --color= -e --exclude --exclude="),
    ("pr checks", REPO + JSON + " --required"),
    ("pr list", REPO + LIST + " -B --base --base= -H --head --head= -S --search --search= -d --draft"),
    ("pr status", REPO + JSON + " -c --conflict-status"),
    ("issue view", REPO + JSON + " -c --comments"),
    ("issue list", REPO + LIST + " -S --search --search= --mention --mention= -m --milestone "
                                 "--milestone="),
    ("repo view", JSON + " -b --branch --branch="),
    ("run view", REPO + JSON + " -a --attempt --attempt= -j --job --job= --log --log-failed "
                               "--exit-status -v --verbose"),
    ("run list", REPO + JSON + " -b --branch --branch= -c --commit --commit= -e --event --event= -L "
                               "~-L\\d+ --limit --limit= -s --status --status= --workflow "
                               "--workflow= -u --user --user="),
    ("search prs", FIND), ("search issues", FIND),
    # no field and no input, so the method stays GET; --hostname would send the call elsewhere
    ("api", """--help -i --include --paginate --slurp --silent -q --jq --jq= -t --template --template=
        -X --method ~-X(?i:get) ~--method=(?i:get) -H --header ~-H(?i:accept:).*
        ~--header=(?i:accept:).*"""),
)}


def api(rest):
    """`gh api`: one GET of one REST path, no header but Accept."""
    paths, it = [], iter(rest)
    for a in it:
        if a in ("-X", "--method"):
            if next(it, "").lower() != "get":
                raise Refused("api only sends GET requests")
        elif a in ("-H", "--header"):
            if not next(it, "").lower().startswith("accept:"):
                raise Refused("api only takes an Accept header")
        elif a in ("-q", "--jq", "-t", "--template"):
            next(it, None)
        elif not a.startswith("-"):
            paths.append(a)
    if "--help" not in rest and (len(paths) != 1 or "://" in paths[0]
                                 or "graphql" in re.split("[/?]", paths[0].lower())):
        raise Refused("api needs one REST path of github.com")


def gh(real, args, env):
    """The arguments for the real gh, or Refused."""
    if args == ["--version"]:
        return args
    n = 1 if args[:1] == ["api"] else 2
    name = " ".join(args[:n])
    if name not in GH:
        raise Refused("allowed: " + ", ".join(sorted(GH)))
    check(GH[name], args[n:])
    if name == "api":
        api(args[n:])
    return args


# Both -----------------------------------------------------------------------

def check(allowed, args):
    """Refused if an argument that starts with "-" is not allowed; returns the other arguments."""
    for a in args:
        if a.startswith("-") and not allowed.fullmatch(a):
            raise Refused(f"the option {a.split('=')[0]} is not on the read-only list")
    return [a for a in args if not a.startswith("-")]


# Variables that reach the real program, besides HOME, PATH and the config dirs of the launch.
PASS = ("LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ", "TMPDIR", "USER", "LOGNAME", "NO_COLOR",
        "SSH_AUTH_SOCK", "GH_TOKEN", "GITHUB_TOKEN", "SSL_CERT_FILE", "SSL_CERT_DIR", "http_proxy",
        "https_proxy", "all_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")
# GIT_ASKPASS is set but empty: git then asks no program, also not the one in core.askPass.
FIXED = {"GIT_PAGER": "cat", "PAGER": "cat", "GH_PAGER": "cat", "GIT_TERMINAL_PROMPT": "0",
         "GIT_ASKPASS": "", "GIT_ALLOW_PROTOCOL": "https:ssh", "GIT_OPTIONAL_LOCKS": "0",
         "GH_PROMPT_DISABLED": "1"}


def main():
    conf, args = json.loads(sys.argv[1]), sys.argv[2:]
    tool, real = conf["tool"], conf["real"]
    env = {**{k: os.environ[k] for k in PASS if k in os.environ}, **conf["env"], **FIXED}
    try:
        argv = {"git": git, "gh": gh}[tool](real, args, env)
        for name in ("SIGPIPE", "SIGXFSZ"):  # Python ignores them; the real program must not
            signal.signal(getattr(signal, name), signal.SIG_DFL)
        os.execve(real, [real, *argv], env)
    except (Refused, OSError, ValueError) as e:
        print(f"slack-review guard: '{shlex.join([tool, *args])}' is blocked: review sessions are "
              f"read-only ({e}).", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
