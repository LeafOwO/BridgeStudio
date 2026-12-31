"""Build the public source profile without walking runtime or content trees."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ('agent_gateway annotations batch civitai_hub extractor gallery hello image intake lora lora_hub meta models preset prompt '
           'creative_studio previz qqcollect qqinbox queue run setup status studio style tag_library toolflow web workflow '
           'console webui node_manager model_hub env_manager').split()
GROUPS = {
    'plugins/creative_studio': 'README.md workspace.py assistant.py assistant_tools.py jobs.py vision.py prompt_craft.py skill_library.py',
    'plugins/creative_studio/static': 'index.html studio.css model.js canvas.js app.js assistant.js replies.js library.js skills.js',
    '.github/workflows': 'offline.yml',
    '': '.gitignore .gitattributes LICENSE 00-使用与维护手册.html 01-给AI的操作与维护指南.txt README.md CHANGELOG.md AGENTS.md FOR_AI.md SECURITY.md THIRD_PARTY.md requirements.txt pyproject.toml 启动面板.cmd',
    'bin': 'agent.cmd comfyctl.cmd comfyctl-web.cmd galleryctl.cmd promptctl.cmd upgrade.cmd 允许手机访问.cmd',
    'docs': 'README.md quickstart.md user.md features.md maintenance.md troubleshooting.md agent-gateway.md plugin-dev.md workers.md release.md upgrade.md ai-upgrade.md previz.md plugin-management.md workflow-adaptation.md platform-features.md',
    'py': 'main.py',
    'py/agentbridge': '__init__.py capabilities_builtin.py cli.py comfy.py comfy_media.py web_access.py plugin_catalog.py config.py filelock.py output.py pathsafe.py plugins.py sqlite_util.py win_dpapi.py media_meta.py worker.py worker_child.py registry.py workflow_store.py ws.py tray.py node_catalog.py instances.py gitmirror.py tasks.py downloads.py plugin_logs.py hostinfo.py permissions.py plugin_settings.py plugin_packages.py remote.py node_ops.py models_ops.py env_ops.py env_snapshot.py recipe.py',
    'py/agentbridge/services': '__init__.py applog.py batch.py comfy_log.py gallery.py image.py lora.py meta.py models.py nodes.py presets.py progress.py prompt.py queue.py queue_memory.py run.py run_api.py setup.py workflow_fields.py status.py studio.py update.py web.py workflow.py',
    'web': 'server.py',
    'web/static': 'index.html plugin-manage.js theme.css theme-panel.css theme.js jobs.css studio.css desk.css desk.js composer.css composer.js shell.js shell.css panel.css panel.js bridge-sdk.js core.js app.js gallery.js jobs.js presets-lora.js settings.js setup.js status.js shelf-keys.js workflow.js media-shelf.js media-shelf.css shelf-reroll.js shelf-reroll.css shelf-library.js shelf-library.css shelf-drag.js platform-ui.js platform-extra.css command-palette.js command-palette.css kano-extras.js',
    'workflows/_builtin': 'moss.json moss.api.json anima.json anima.api.json krea2.json krea2.api.json mimi_moss_k2.json mimi_moss_k2.api.json mimi_moss_k2.moss.api.json mimi_moss_k2.k2.api.json mimi_moss_k2_native.json mimi_moss_k2_native.api.json mimi_moss_k2_native.moss.api.json mimi_moss_k2_native.k2.api.json',
    'companions/desktop': 'Desktop.cs Service.cs Removal.cs RemovalFiles.cs RemovalPlan.cs build_removal.py app.manifest app.config build.py desktop_host.py README.md',
    'plugins/annotations': 'store.py translate.py',
    'plugins/annotations/static': 'index.html annotations.js annotations-page.js annotations.css',
    'plugins/workflow': 'web_api.py meta.py',
    'plugins/run': 'web_api.py',
    'plugins/queue': 'web_api.py',
    'plugins/gallery': 'web_api.py shelf.py folders.py sharing.py metadata.py reroll.py reroll_map.py extra.py',
    'plugins/image': 'web_api.py',
    'plugins/models': 'web_api.py',
    'plugins/preset': 'web_api.py',
    'plugins/lora': 'web_api.py',
    'plugins/lora_hub': 'catalog.py files.py lab.py manager.py metadata.py sites.py styles.py README.md',
    'plugins/lora_hub/static': 'index.html app.css app.js logic.js',
    'plugins/civitai_hub': 'assets.py buzz.py client.py daily.py generate.py generate_mapping.py generate_preflight.py media.py normalize.py plugin.py README.md',
    'plugins/civitai_hub/static': 'index.html app.css app.js',
    'plugins/setup': 'web_api.py',
    'plugins/status': 'launcher.py metrics.py',
    'plugins/hello': 'README.md',
    'plugins/hello/wordstats': 'manifest.json plugin.py',
    'plugins/webui/static': 'index.html app.css app.js',
    'plugins/node_manager/static': 'index.html app.css app.js',
    'plugins/model_hub/static': 'index.html app.css app.js',
    'plugins/env_manager/static': 'index.html app.css app.js',
    'plugins/console/static': 'index.html app.css app.js',
    'plugins/qqinbox': 'inbox.py receiver.py README.md',
    'plugins/qqinbox/static': 'index.html app.css app.js',
    'companions/astrbot_plugin_studio_inbox': 'main.py bridge.py _conf_schema.json metadata.yaml README.md',
    'plugins/intake': 'prompt_cards.py capabilities.py standalone.py README.md',
    'plugins/intake/intake_core': '__init__.py api.py api_ingest.py api_catalog.py api_export.py assets.py contribution.py inspect_media.py availability.py errors.py importer.py libraries.py lib_io.py lib_md.py lib_dedupe.py lib_registry.py lib_styles.py style_render.py lib_prompts.py metadata.py node_push.py resources.py thumbs.py',
    'plugins/extractor': 'mix.py mix_drafts.py',
    'plugins/extractor/terminal_core': '__init__.py errors.py importers.py jsonio.py normalize.py render.py scan.py store.py store_core.py store_volumes.py store_search.py store_settings.py store_migrate.py',
    'plugins/toolflow/toolflow_core': '__init__.py adapter.py analyzer.py api.py assets.py bridge.py cli.py controls.py editor.py errors.py format.py importer.py mimi.py recipes.py runner.py store.py uiconvert.py',
    'plugins/style': 'service.py README.md',
    'plugins/toolflow': 'README.md',
    'plugins/style/static': 'index.html style.css style-page.js',
    'plugins/previz': 'README.md',
    'plugins/previz/previz_core': '__init__.py errors.py catalog.py schema.py store.py checks.py cdp.py headless.py refs.py service.py',
    'plugins/previz/data': 'projections.json poses.json views.json scenes.json modules.json render_modes.json sample_spec.json',
    'plugins/previz/static': 'index.html app.css projections.js engine.js app.js headless.html headless.js',
    'plugins/qqcollect': 'README.md',
    'plugins/qqcollect/qqcollect_core': '__init__.py config.py store.py qce.py textscan.py service.py integration.py thumbs.py groupfiles.py file_jobs.py transfers.py',
    'plugins/qqcollect/static': 'index.html app.css app.js logic.js',
    'plugins/tag_library': 'README.md',
    'plugins/tag_library/tag_library_core': '__init__.py errors.py taxonomy.py text.py db.py query.py decisions.py importers.py anima.py hf_tags.py service.py',
    'plugins/tag_library/data': 'taxonomy.json static_tag_data.seed.json general_card_registry.seed.json',
    'plugins/tag_library/static': 'index.html app.css logic.js app.js',
    'plugins/intake/static': 'index.html app.css app.js app-core.js app-ingest.js app-styles.js app-gen.js app-gallery.js app-manage.js logic.js',
    'plugins/extractor/static': 'index.html app.css app.js app-core.js app-render.js app-actions.js app-import.js app-pick.js app-wardrobe.js app-native.js core.js',
    'plugins/toolflow/static': 'index.html app.css app.js adapter.css adapter.js',
    'tools': 'source_release.py build_manual.py plugin_package.py portable.py runtime-win64.json upgrade.py launch.py ui2api.py harden_firewall.ps1 verify_release.py',
    'companions/ComfyUI-Image-Meta-Inspector': '__init__.py nodes.py parsers.py web/image_meta_inspector.js README.md',
    'tests': 'maintenance_smoke.py civitai_ui.test.cjs bridge-sdk.test.cjs shelf-keys.test.cjs test_builtin_workflows.py test_tray.py test_desktop_host_integration.py theme.test.cjs test_lorahub.py test_lorahub_catalog.py test_lorahub_files.py test_lorahub_manager.py test_lorahub_draft.py lorahub.test.cjs lorahub_draft.test.cjs run_release.py test_source.py test_studio.py test_assets.py test_rebuild.py test_workers.py test_plugin_package.py test_host.py test_intake_paths.py test_mix.py test_launcher.py test_inspector.py test_qqinbox.py test_qqreceiver.py test_astrbridge.py test_contribution.py test_inspect_media.py test_qqcollect.py test_qqcollect_http.py qqcollect.test.cjs studio.test.cjs qqinbox.test.cjs test_agent_gateway.py test_jobs.py jobs.test.cjs test_queue_memory.py test_annotations.py annotations.test.cjs test_desktop_lifecycle.py test_reroll_http.py test_reroll_mapping.py test_reroll_queue.py test_reroll_drafts.py reroll.test.cjs test_gallery_shelf.py test_gallery_folders.py test_gallery_metadata.py test_gallery_drag.py media-shelf.test.cjs shelf-library.test.cjs test_merged_host.py offline.py test_setup_flow.py test_toolflow_import.py test_core_utils.py test_static_gates.py test_style_recipe.py test_update.py update-ui.test.cjs test_tag_library.py tag-library.test.cjs intake-gen.test.cjs test_previz.py previz.test.cjs previz-golden.json setup-wizard.test.cjs qa-ui-regressions.test.cjs test_lora_presets_api.py plugin-manage-ui.test.cjs test_plugin_management.py',
    'plugins/civitai_hub/tests': 'test_assets_link.py test_buzz.py test_client.py test_daily.py test_generate.py test_http.py test_media.py test_proxy.py',
}
GROUPS['tests'] += ' test_group_files.py test_release_privacy.py test_instances.py test_gitmirror.py test_tasks_downloads.py test_plugin_platform.py test_workflow_gallery_extra.py test_console_webui.py test_update_notes.py test_node_ops.py test_model_hub.py test_env_ops.py kano-ui.test.cjs'
GROUPS['py/agentbridge/services'] += ' prompt_sources.py prompt_tuning.py prompt_native.py prompt_library.py'
GROUPS['tests'] += ' test_prompt_sources.py wardrobe.test.cjs'
GROUPS['tests'] += ' test_creative_studio.py creative.test.cjs'
GROUPS['tests'] += ' inspector-ui.test.cjs'
GROUPS['web/static'] += ' creative-bridge.js workspaces.js workspaces.css'
GROUPS['web/static'] += ' creation-stats.js creation-stats.css'
GROUPS['web/static'] += ' studio-edits.js'
GROUPS['py/agentbridge/services'] += ' studio_edits.py'
GROUPS['py/agentbridge/services'] += ' studio_chain.py'
GROUPS['plugins/gallery'] += ' semantic.py'
GROUPS['web/static'] += ' studio-chain.js shelf-tools.js shelf-tools.css'
GROUPS['tests'] += ' test_studio_chain.py shelf-tools.test.cjs'
GROUPS['py/agentbridge/services'] += ' studio_sweep.py'
GROUPS['web/static'] += ' lora-sweep.js lora-sweep.css'
GROUPS['tests'] += ' test_studio_sweep.py lora-sweep.test.cjs'
GROUPS['py/agentbridge/services'] += ' studio_session.py'
GROUPS['web/static'] += ' studio-session.js'
GROUPS['plugins/creative_studio/static'] += ' studio-tools.js studio-ui.css icons.js'
GROUPS['plugins/creative_studio'] += ' LUCIDE-LICENSE.txt'
GROUPS['docs/images'] = 'studio.png composition.png storyboard.png ai-craft.png'
GROUPS['docs'] += ' screenshots.json bridge-share.md'
GROUPS['tests'] += ' test_workflow_adapter.py'
GROUPS['plugins/toolflow/static'] += ' loras.js styles.css styles.js chat.js chat.css image-review.js image-review.css'
GROUPS['web/static'] += ' agent-bindings.js image-drop.js'
GROUPS['py/agentbridge'] += ' local_agents.py process_tree.py'
GROUPS['tests'] += ' image-review.test.cjs test_local_agents.py'
GROUPS['web/static'] += ' help.js help.css workbench-grid.js workbench-grid.css'
GROUPS['plugins/toolflow/static'] += ' creative.js layout.js references.js previz.js'
GROUPS['plugins/creative_studio/static'] += ' workflow.js'
GROUPS['tests'] += ' help.test.cjs workbench-grid.test.cjs workflow-inputs.test.cjs'
GROUPS['py/agentbridge'] += ' bridge_share.py'
GROUPS['companions/ComfyUI-Image-Meta-Inspector'] += ' bridge_share.py'
GROUPS['tests'] += ' test_bridge_share.py'
GROUPS['plugins/creative_studio/skills/prompt-craft'] = 'SKILL.md LICENSE'
GROUPS['plugins/creative_studio/skills/fantasy-design'] = 'SKILL.md'
GROUPS['plugins/creative_studio/skills/fantasy-design/references'] = 'design.md terms.md examples.md'
GROUPS['plugins/creative_studio/skills/prompt-craft/references'] = (
    'aesthetic-craft.md anime-ip-pack.md bridge-previz.md cinematic-lighting.md critique-and-rules.md '
    'directing-tensions.md director-core.md east-asian-poster.md genre-playbooks.md '
    'kinetic-type-poster.md manga-and-storyboard.md micro-anatomy.md moss-layout.md '
    'moss_pitfalls.json multi-engine-guide.md onboarding-aesthetic.md personal_profile.json '
    'perspectives-27.md reverse-engineer.md starter_bank.json structure-bank.md user_bank.json')
GROUPS['tests'] += ' bench_plugin_bus.py installer_smoke.py'
GROUPS['companions/ComfyUI-BridgeStudio-Style-Recorder'] = '__init__.py recorder.py trace.py web/recorder.js README.md'
GROUPS['py/agentbridge'] += ' style_record.py'
GROUPS['tests'] += ' test_style_recorder.py style-recorder.test.cjs'
GROUPS['companions/desktop'] += ' MaintenanceGate.cs Registration.cs Setup.cs SetupPlan.cs build_setup.py portable-manifests.json'


def collect() -> dict[str, bytes]:
    groups = {**GROUPS, **{f'plugins/{p}': 'manifest.json plugin.py ' + GROUPS.get(f'plugins/{p}', '') for p in PLUGINS}}
    files = {}
    for folder, names in groups.items():
        for name in names.split():
            path = ROOT / folder / name
            rel = path.relative_to(ROOT).as_posix()
            if (path.resolve() != path or not path.is_file() or not path.is_relative_to(ROOT)
                    or '..' in path.parts or path.is_symlink()):
                raise ValueError(f'linked source: {rel}')
            data = path.read_bytes()
            if name.endswith('.cmd'):
                data = data.replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
            files[rel] = data
    return files


PRIVATE = {
    'profile': r'(?i)(?:file:/{2,3}(?:[a-z]:/|localhost/)|[\\/](?:users|home)[\\/]+[\w.-]+[\\/]+)',
    'url_auth': r'(?i)https?://[^/\s@"<>]+:[^/\s@"<>]+@',
    'service_key': r'(?i)\b(?:AIza[\w-]{35}|glpat-[\w-]{20,}|npm_[a-z0-9]{30,})\b',
    'drive': r'(?i)(?<![\w])(?:[a-z]:[\\/])',
    'home': r'(?i)/(?:home|users)/[\w.-]+/',
    'lan': r'(?<![\d.])(?:192\.168|10\.\d+|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+(?![\d/])',
    'key': (r'(?i)-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|'
            r'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|github_pat_[a-z0-9_]{20,}|'
            r'\bgh[ousr]_[a-z0-9_]{25,}|\bhf_[A-Za-z0-9]{20,}|\bxox[baprs]-[A-Za-z0-9-]{10,}'),
    'secret': (r'(?i)\b(?:sk-[a-z0-9_-]{20,}|ghp_\w{24,}|bearer\s+[a-z0-9._-]{24,}|'
               r'eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})'),
}


def audit(files):
    issues = []
    approved = json.loads(files.get('docs/screenshots.json', b'{}'))
    for rel, data in files.items():
        if rel.startswith('docs/images/') and rel.endswith('.png'):
            if (not data.startswith(b'\x89PNG\r\n\x1a\n') or len(data)>3*1024*1024
                    or hashlib.sha256(data).hexdigest()!=approved.get(rel)):
                raise ValueError('Screenshot must be reviewed: '+rel)
            continue
        text = data.decode('utf-8-sig')
        if rel.endswith('.py'):
            compile(text, rel, 'exec')
        if rel.endswith('.json'):
            json.loads(text)
        for label, pattern in PRIVATE.items():
            for match in re.finditer(pattern, text):
                issues.append(f'{rel}:{text.count(chr(10), 0, match.start()) + 1} [{label}]')
    if issues:
        raise SystemExit('\n'.join(issues))


def public_contract(files, version):
    from posixpath import normpath, dirname, join
    from urllib.parse import unquote
    if len(PLUGINS) != len(set(PLUGINS)):
        raise ValueError('Duplicate plugin')
    for key in ('README.md', 'CHANGELOG.md', 'docs/README.md'):
        if version not in files[key].decode('utf8'):
            raise ValueError('Document version mismatch: ' + key)
    for plugin in PLUGINS:
        meta = json.loads(files[f'plugins/{plugin}/manifest.json'])
        if meta['id'] != plugin or not meta['version']:
            raise ValueError('Invalid plugin: ' + plugin)
    for name, data in files.items():
        if not name.endswith('.md'):
            continue
        for dest in re.findall(r'\]\(([^)]+)\)', data.decode('utf8')):
            if dest.startswith(('https://', '#')):
                continue
            target = normpath(join(dirname(name), unquote(dest.split('#')[0])))
            if target not in files:
                raise ValueError(f'Broken link: {name} -> {target}')


def checked_source():
    files = collect()
    audit(files)
    version = re.search(r'__version__ = "([^"]+)"', files['py/agentbridge/__init__.py'].decode())[1]
    if f'version = "{version}"' not in files['pyproject.toml'].decode():
        raise ValueError('version mismatch')
    for name, expected in (('Service.cs', f'const string Version = "{version}";'),
                           ('Desktop.cs', f'AssemblyVersion("{version}.0")')):
        if expected not in files['companions/desktop/' + name].decode('utf-8-sig'):
            raise ValueError('desktop version mismatch: ' + name)
    public_contract(files, version)
    return version, files


def build(out=None):
    version, files = checked_source()
    manifest = dict(version=version, profile='source', files={k: hashlib.sha256(v).hexdigest() for k, v in files.items()})
    print(f'v{version}: {len(files)} files, {len(PLUGINS)} plugins, audit OK')
    if out:
        files['MANIFEST.json'] = json.dumps(manifest, sort_keys=True, indent=2).encode()
        with zipfile.ZipFile(out, 'x') as z:
            for key, value in sorted(files.items()):
                info = zipfile.ZipInfo('agent-bridge/' + key)
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                z.writestr(info, value, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        print(hashlib.sha256(Path(out).read_bytes()).hexdigest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='validate the source file list')
    parser.add_argument('--out', type=Path, help='write a new zip after validation')
    build(parser.parse_args().out)
