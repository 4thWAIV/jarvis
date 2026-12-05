"""Compile presentation/1 through the existing deck construction and policy."""
from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from jarvis import (decision_package as dp, deck_capacity, diagram_layout, package_story, package_understanding,
                    picture_proof, presentation_data, presentation_proof)
from jarvis.presentation_schema import (COMPONENTS, BarObject, ChartObject, ContentSlide,
                                        DiagramObject, FiguresObject, ImageObject, SourceRef,
                                        StepsObject, TableObject, TextObject, VectorObject,
                                        link_words, node_words, words)
from jarvis.presentation_source import DeckCompileError, DeckDiagnostic, Source, read_source

ASSETS = Path(__file__).with_name("presentation_assets")


@dataclass(frozen=True)
class CompiledDeck:
    source_sha256: str
    package_source: Path
    target_index: Path


_ordered_objects = presentation_proof.ordered_objects


def _targets(source: Source) -> list[dict]:
    doc = source.document
    entries = []
    decisions = {decision.id: decision for decision in doc.decisions}
    authored = SourceRef(reference=doc.id)
    for slide in doc.slides:
        def add(member, kind, name, ref, dom_id=None):
            entries.append({"document":doc.id,"source_sha256":source.digest,"member":member,
                            "slide":slide.id,"kind":kind,"accessible_name":name,
                            "reference":ref.reference,"source_member":ref.member,
                            "dom_id":dom_id or "presentation-main-" + member})
        if not isinstance(slide, ContentSlide):
            decision = decisions[slide.decision]
            add(slide.id, "slide", decision.question, authored, "d-" + decision.id)
            add(decision.id, "decision", decision.question, authored, "d-" + decision.id)
            for option in decision.options:
                add(option.id, "option", option.name, authored, "opt-" + decision.id + "-" + option.id)
            # What it shows beside its words, in its context area: every
            # object and its parts a target narration can light.
            for obj in decision.objects:
                _object_targets(obj, add, source.pictures)
            continue
        add(slide.id, "slide", slide.title, authored, "presentation-slide-" + slide.id)
        add(slide.id + "-title", "title", slide.title, authored)
        for obj in _ordered_objects(slide):
            _object_targets(obj, add, source.pictures)
    return entries


def _object_targets(obj, add, pictures: dict) -> None:
    """An object's targets, and its parts' (paragraphs and runs, items,
    shapes, bars, rows and cells, a diagram's groups, nodes and connectors,
    a chart's points, an SVG picture's elements with an id, `pictures` the
    source's proven pictures by asset id)."""
    if isinstance(obj, TextObject):
        add(obj.id,"text"," ".join(run.text for p in obj.paragraphs for run in p.runs),obj.source)
        for paragraph in obj.paragraphs:
            add(paragraph.id,"paragraph","".join(r.text for r in paragraph.runs),obj.source)
            for run in paragraph.runs:
                add(run.id,"run",run.text,obj.source)
    elif isinstance(obj, COMPONENTS):
        add(obj.id,obj.type," ".join(words(obj)),obj.source)
        if isinstance(obj, (FiguresObject, StepsObject)):
            kind = "figure" if isinstance(obj, FiguresObject) else "step"
            for item, said in zip(obj.items, words(obj)):
                add(item.id,kind,said,obj.source)
    else:
        add(obj.id,obj.type,obj.alt,obj.source)
        if isinstance(obj, ImageObject):
            # An SVG's parts, drawn inline (`_inline_pictures`).
            picture = pictures.get(obj.asset)
            for part in (picture.parts if picture is not None else ()):
                add(f"{obj.id}-{part}","part",f"{obj.alt} ({part})",obj.source)
        elif isinstance(obj, VectorObject):
            for shape in obj.members:
                add(shape.id,shape.type,shape.alt,obj.source)
        elif isinstance(obj, BarObject):
            for bar in obj.bars:
                add(bar.id,"bar",f"{bar.label}: {bar.value:g} {obj.units}",bar.source)
        elif isinstance(obj, TableObject):
            for row in obj.rows:
                add(row.id,"row"," | ".join(row.cells),obj.source)
            for row, ids in zip(obj.rows, presentation_data.cell_ids(obj)):
                for n, cell in enumerate(ids):
                    head = f"{obj.head[n]}: " if obj.head else ""
                    add(cell,"cell",head + row.cells[n],obj.source)
        elif isinstance(obj, DiagramObject):
            # Every group, node and connector a target narration can light.
            for group in obj.groups:
                add(group.id,"group",group.label,obj.source)
            for node in obj.nodes:
                add(node.id,"node",node_words(node),obj.source)
            for link in obj.links:
                add(link.id,"connector",link_words(obj,link),obj.source)
        elif isinstance(obj, ChartObject):
            for series in obj._drawn["series"]:
                for point in series["points"]:
                    add(point["id"],"point",f"{series['label']}, {point['name']}",obj.source)


def _inline_pictures(source: Source, objects) -> dict:
    """Each picture object whose SVG has parts, by its id: its markup for
    presentation.js to draw inline, every id made the object's
    (`presentation-main-<object id>-<element id>`, its part's target), so
    the story helper rings that element's own box. Any other picture is an
    image."""
    assets = {asset.id: asset for asset in source.document.assets}
    out = {}
    for obj in objects:
        picture = source.pictures.get(getattr(obj, "asset", None))
        if isinstance(obj, ImageObject) and picture is not None and picture.parts:
            raw = (source.path.parent / assets[obj.asset].path).read_bytes()
            out[obj.id] = picture_proof.inline_svg(raw, f"presentation-main-{obj.id}-")
    return out


def _deck(source: Source, targets: list[dict]) -> dict:
    """Project visible words and cues into the shared briefing/decision model."""
    doc=source.document
    assets={asset.id:asset for asset in doc.assets}
    selectors={target["member"]:"#"+target["dom_id"] for target in targets}
    slides=[]
    for slide in doc.slides:
        if not isinstance(slide,ContentSlide):
            slides.append({"decision":slide.decision})
            continue
        blocks=[]
        for obj in _ordered_objects(slide):
            if isinstance(obj,TextObject):
                blocks.extend({"p":"".join(run.text for run in p.runs)} for p in obj.paragraphs)
            elif isinstance(obj,ImageObject):
                blocks.append({"picture":assets[obj.asset].path,"alt":obj.alt})
            elif isinstance(obj,(BarObject,ChartObject,DiagramObject,*COMPONENTS)):
                blocks.extend({"p":said} for said in words(obj))
            elif isinstance(obj,TableObject):
                blocks.append({"table":{**({"head":obj.head} if obj.head else {}),"rows":[r.cells for r in obj.rows],
                                        "rowHeads":obj.rowHeads}})
            else:
                blocks.append({"p":obj.alt})
        slides.append({"id":"presentation-slide-" + slide.id,"title":slide.title,"blocks":blocks,
                       **({"short":slide.short} if slide.short else {}),
                       "beats":[{"say":cue.say,"targets":[selectors[t] for t in cue.focus]} for cue in slide.narration]})
    decisions=[]
    for decision in doc.decisions:
        data=decision.model_dump(exclude_none=True)
        for field in ("picture","compare"):
            if field in data:
                data[field]=assets[data[field]].path
        for option in data["options"]:
            if "picture" in option:
                option["picture"]=assets[option["picture"]].path
            if not option.get("opens"):
                option.pop("opens",None)
        if not data.get("needs_words"):
            data.pop("needs_words",None)
        # Narration in cues: each a beat lighting the objects it names.
        cues=data.pop("narration",None)
        if cues:
            data["beats"]=[{"say":cue["say"],"targets":[selectors[t] for t in cue["focus"]]} for cue in cues]
        decisions.append(data)
    return {"name":doc.id,"title":doc.title,"purpose":doc.purpose,"conclusion":doc.conclusion,
            **({"language":doc.language} if doc.language else {}),"slides":slides,"decisions":decisions}


def _prove(parsed: Source, folder: Path, deck: dict, targets: list[dict], story: dict) -> None:
    """The static proof on the built folder: pictures at every frame, story
    targets and template bytes; written into the package as
    .jarvis/layout-proof.json, or DeckCompileError naming each failure."""
    failures = presentation_proof.prove_pictures(parsed, parsed.pictures)
    failures += presentation_proof.prove_text()
    failures += presentation_proof.prove_diagrams(parsed)
    failures += presentation_proof.prove_decision_bands(parsed)
    failures += presentation_proof.prove_targets(story, targets, deck)
    failures += presentation_proof.prove_templates(folder)
    if failures:
        raise DeckCompileError(tuple(parsed.diagnostic(
            "layout", failure.message, member=failure.member if failure.member in parsed.nodes else None,
            profile=f"{failure.frame[0]:.0f}x{failure.frame[1]:.0f}" if failure.frame else None)
            for failure in failures))
    presentation_proof.write(folder, presentation_proof.record(parsed, failures, story))


def compile_deck(source: Path, output: Path) -> CompiledDeck:
    """Compile presentation/1 to existing package input, proven
    (presentation_proof) without a browser, or raise DeckCompileError."""
    from jarvis.make_package import built_language, prepare_deck
    parsed=read_source(source, language=built_language())
    output=output.resolve()
    output.mkdir(parents=True,exist_ok=True)
    destination=output/parsed.document.id
    if destination.exists() or parsed.path.is_relative_to(destination):
        parsed.fail("production","Compiler output already exists or overlaps source input.")
    targets=_targets(parsed)
    try:
        deck=prepare_deck(_deck(parsed,targets),parsed.path.parent)
        builder=dp.builder()
        package_story.parse(package_story.encode(builder.story(deck)))
        with tempfile.TemporaryDirectory(prefix="presentation-",dir=output) as temporary:
            folder=Path(temporary)/parsed.document.id
            builder.build_deck(deck,parsed.path.parent,folder)
            package_understanding.prepare_deck(folder,deck,builder,parsed.path.parent)
            for asset in parsed.document.assets:
                path=folder/asset.path
                if path.name in builder.FIXED or path.resolve() in {p.resolve() for p in folder.glob("*") if p.is_file()}:
                    # Already copied decision/content pictures are the same declared bytes.
                    if path.is_file() and path.read_bytes()==(parsed.path.parent/asset.path).read_bytes():
                        continue
                    parsed.fail("asset","Asset path collides with a generated package member.",member=asset.id)
                path.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(parsed.path.parent/asset.path,path)
            for name in ("presentation.js","presentation.css"):
                shutil.copy2(ASSETS/name,folder/name)
            frozen = {}
            for reference in parsed.document.references:
                if reference.kind == "file":
                    evidence = (parsed.path.parent / reference.locator).read_bytes()
                    relative = "reference-evidence/" + reference.id + ".bin"
                    snapshot = folder / relative
                    snapshot.parent.mkdir(exist_ok=True)
                    snapshot.write_bytes(evidence)
                    frozen[reference.id] = {"path": relative, "sha256": hashlib.sha256(evidence).hexdigest()}
            # Every object a slide or a decision shows (a decision's in its
            # context area, presentation.js renderShown).
            objects=[obj for holder in (*parsed.document.slides,*parsed.document.decisions)
                     for obj in getattr(holder,"objects",[])]
            charts={obj.id:obj._drawn for obj in objects if isinstance(obj,ChartObject)}
            diagrams={obj.id:obj._drawn for obj in objects if isinstance(obj,DiagramObject)}
            decisions=parsed.document.decisions
            shown={k:v for n,decision in enumerate(decisions)
                   for k,v in deck_capacity.shown_heights(decision,n,decisions).items()}
            # How each decision's objects are arranged in its band, the
            # program's one decision (deck_capacity.shown): presentation.js
            # draws exactly that, choosing nothing.
            arranged={decision.id:deck_capacity.shown(decision,n,decisions).arranged
                      for n,decision in enumerate(decisions) if decision.objects}
            model={"frozen_references":frozen,"document":parsed.document.model_dump(exclude_none=True),"charts":charts,"diagrams":diagrams,"pictures":_inline_pictures(parsed,objects),"shown":shown,"arranged":arranged,"diagram_arrow":diagram_layout.spec()["arrow"],"source_sha256":parsed.digest,"targets":targets,"story":builder.story(deck)}
            (folder/"presentation-data.js").write_text("window.PRESENTATION = "+json.dumps(model,ensure_ascii=False)+";\n",encoding="utf-8")
            (folder/"source.yaml").write_bytes(parsed.raw)
            (folder/"target-index.json").write_text(json.dumps(targets,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
            entry=folder/"index.html"
            html=entry.read_text().replace('<link rel="stylesheet" href="deck.css">','<link rel="stylesheet" href="deck.css">\n  <link rel="stylesheet" href="presentation.css">')
            html=html.replace('<script src="deck.js"></script>','<script src="presentation-data.js"></script>\n  <script src="presentation.js"></script>\n  <script src="deck.js"></script>')
            entry.write_text(html,encoding="utf-8")
            manifest_path=folder/"package.json"
            manifest=json.loads(manifest_path.read_text())
            brief=folder/manifest["brief"]
            with brief.open("a",encoding="utf-8") as stream:
                stream.write("\n## Presentation source\n\nThe following exact source model supplies the visible objects, their reading order, named members, provenance and narration. "
                             "presentation.js renders those objects in JARVIS's named layouts; presentation.css (generated from the layout spec) places them, and .jarvis/layout-proof.json records the static proof of their pictures, story targets and renderer files. source.yaml preserves the authored bytes. "
                             "target-index.json binds each member to its source revision and generated element. The existing deck.js owns navigation and all answer recording.\n\n```json\n"+json.dumps(model,indent=2,ensure_ascii=False)+"\n```\n")
            for path in builder.zip_package.files(folder):
                relative=path.relative_to(folder).as_posix()
                if relative not in {"package.json",manifest["brief"]}:
                    manifest["understanding"].setdefault(relative,manifest["brief"])
            manifest_path.write_text(json.dumps(manifest,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
            package_understanding.validate(folder,manifest,builder.zip_package.files(folder))
            _prove(parsed,folder,deck,targets,builder.story(deck))
            shutil.move(str(folder),destination)
    except (dp.Refused,package_story.StoryError,OSError) as error:
        messages=error.problems if isinstance(error,dp.Refused) else [str(error)]
        raise DeckCompileError(tuple(parsed.diagnostic("production",message) for message in messages)) from None
    return CompiledDeck(parsed.digest,destination,destination/"target-index.json")
