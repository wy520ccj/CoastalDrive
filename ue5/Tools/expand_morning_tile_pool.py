"""将 ExpresswayMorning.umap 的 EndlessTile_Morning 瓦片池从 4 块安全扩充至 6 块（覆盖 slot -1..+4 = 前向 4–5 km），完全复用现有美术/材质/光照不做任何修改。"""

import unreal as ue

MAP_PATH = "/Game/Maps/ExpresswayMorning/ExpresswayMorning"
TAG = ue.Name("EndlessTile_Morning")
TARGET_COUNT = 6
ADVANCE_CM = 100000.0

level_sub = ue.get_editor_subsystem(ue.LevelEditorSubsystem)
actor_sub = ue.get_editor_subsystem(ue.EditorActorSubsystem)

if not level_sub.load_level(MAP_PATH):
    raise RuntimeError(f"Failed to load {MAP_PATH}")

all_actors = actor_sub.get_all_level_actors()
roots = [a for a in all_actors if a and TAG in a.tags]
roots.sort(key=lambda a: a.get_name())
ue.log(f"[ExpandMorning] Found {len(roots)} existing EndlessTile_Morning roots")

if not roots:
    raise RuntimeError("No EndlessTile_Morning root actors found!")

if len(roots) < TARGET_COUNT:
    template_root = roots[0]
    template_children = list(template_root.get_attached_actors(True, True))
    template_loc = template_root.get_actor_location()
    ue.log(f"[ExpandMorning] Template {template_root.get_actor_label()} has {len(template_children)} attached children")

    for new_idx in range(len(roots), TARGET_COUNT):
        slot = new_idx - 1  # slots: -1, 0, +1, +2, +3, +4
        target_loc = ue.Vector(slot * ADVANCE_CM, 0.0, 0.0)
        offset = target_loc - template_loc

        dup_list = actor_sub.duplicate_actors([template_root] + template_children, None, offset)
        if not dup_list:
            raise RuntimeError(f"duplicate_actors returned empty for slot {slot}")

        new_root = None
        new_children = []
        for a in dup_list:
            if TAG in a.tags:
                new_root = a
            else:
                new_children.append(a)
        if new_root is None:
            raise RuntimeError(f"Duplicated root missing EndlessTile_Morning tag for slot {slot}")

        new_root.set_actor_label(f"EndlessTile_Morning_{new_idx:02d}")
        new_root.set_actor_location(target_loc, False, True)
        new_root.set_actor_hidden_in_game(False)
        for ch in new_children:
            ch.set_actor_hidden_in_game(False)
            if ch.get_attach_parent_actor() != new_root:
                ch.attach_to_actor(
                    new_root,
                    ue.Name(),
                    ue.AttachmentRule.KEEP_WORLD,
                    ue.AttachmentRule.KEEP_WORLD,
                    ue.AttachmentRule.KEEP_WORLD,
                    False,
                )
        ue.log(f"[ExpandMorning] Created {new_root.get_actor_label()} at slot={slot:+d} X={target_loc.x:.1f} cm with {len(new_children)} children")

    if not level_sub.save_current_level():
        raise RuntimeError(f"Failed to save {MAP_PATH}")

# Re-verify
final_roots = [a for a in actor_sub.get_all_level_actors() if a and TAG in a.tags]
ue.log(f"[ExpandMorning] DONE: total EndlessTile_Morning roots = {len(final_roots)}")
for r in sorted(final_roots, key=lambda a: a.get_name()):
    ch = list(r.get_attached_actors(True, True))
    loc = r.get_actor_location()
    ue.log(f"  root={r.get_name()} label={r.get_actor_label()} X={loc.x:.0f} children={len(ch)}")
