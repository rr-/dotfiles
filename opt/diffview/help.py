"""The keys, as :h shows them."""

HELP = """\
movement
  j k ↓ ↑          line down / up (takes a count)
  C-d C-u          half page down / up
  C-f C-b space    page down / up
  C-e C-y          scroll the view
  gg G             first / last line, or line N with a count
  H M L            top / middle / bottom of the view
  zz zt zb         cursor line to middle / top / bottom
  h l  0 $         scroll sideways, back to the start, to the end
  :N               line N of the new file
  C-o C-i (tab)    back / forward through the jumps, as in vim: a
                   page left, gg G, a search, ]n ]] } and the like

files and hunks
  C-j C-k  J K     next / previous page: a commit message, or a file
  . ,  ]f [f       the same
  ]d [d            first file of the next / previous directory
  C-p              find a file by name: type a few letters of its
                   path, C-n C-p or ↓ ↑ pick, Enter opens it
  } {  ]c [c       next / previous hunk
  ]] [[  > <       next / previous commit
  za               fold the current file
  + -              more / less context, by a count or 3 lines
  =  F             default context, toggle the full file
  zM zR            fold / unfold every file

tree
  t                show or hide the tree; it follows the diff
  zc zo            fold / unfold the current commit in the tree
  zd               fold every directory but the open file's, or
                   unfold them all again
  (git review)     approved commits fold once you leave them, and
                   directories once all their files are approved; the
                   title and each commit count the files left

review (git review)
  c                comment on the line, on the file from its header,
                   or reply in a thread
  C                comment on the whole commit
  x                resolve the thread, or open it again
  a  M-a           approve the file whose page this is, or on a message
                   page the commit, or take it back (Alt+a); a file's
                   verdict lapses once its diff changes; once every
                   file has one, the commit takes theirs
  r  M-r           request changes, the same way (Alt+r)
  A  R  M-A M-R    approve the commit or request changes on it, from
                   any of its pages (Alt+Shift+a and r); approving it
                   approves each file, and a file that changes later
                   alone goes back to neutral
  ]n [n            next / previous open thread
  ]u [u            next / previous file not approved yet
  ]r [r            next / previous file or commit with changes
                   requested
  zu               hide / show resolved threads
  :approve-file    approve the file whose page this is
  :approve         approve the whole commit, from any of its pages
  :reset           take back the verdicts of this commit and its files
  :resetall        the same, for every commit
  in the prompt    Enter saves, C-e goes on in $EDITOR, Esc drops it

mouse
  click            move the cursor, open a file, fold a directory
  double-click     comment, as c
  wheel            scroll the pane under the pointer
  shift-drag       select text, as without the viewer

other
  / ?  n N         search forward / backward, next / previous match
  e                open $EDITOR at the cursor line
  C-r              rerun git, and read the comments again; the view
                   also follows the repository and the comments by
                   itself as they change, quietly keeping the diff
                   from before while git fails or shows nothing
  :h :help         this list
  q ZZ :q          quit
"""
