function open-notes --description 'Launch AFFiNE from ~/Downloads/Important_Files'
    set -l dir "$HOME/Downloads/Important_Files"

    if not test -d "$dir"
        echo "open-notes: directory not found -> $dir" >&2
        return 1
    end

    set -l found
    for file in "$dir"/*
        test -f "$file"; or continue
        string match -qi 'affine*.appimage' -- (path basename -- "$file"); or continue
        set -a found "$file"
    end

    if test (count $found) -eq 0
        echo "open-notes: no Affine AppImage in $dir" >&2
        return 1
    end

    # If several versions are present, launch the newest one.
    set -l app (printf '%s\n' $found | sort -V | tail -n 1)

    if not test -x "$app"
        chmod +x "$app" 2>/dev/null
        if not test -x "$app"
            echo "open-notes: cannot execute -> $app" >&2
            return 1
        end
    end

    # Systems without FUSE can still run the AppImage by extracting it.
    set -l flags
    if not test -e /dev/fuse
        set flags --appimage-extract-and-run
    end

    setsid "$app" $flags $argv >/dev/null 2>&1 &
    disown $last_pid 2>/dev/null
end
