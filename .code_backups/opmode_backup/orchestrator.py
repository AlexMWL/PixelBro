"""
PixelBro Neural Orchestrator & Memory Swap Controller.
Implements:
1. Context-Aware Multi-Turn Intent Router (combines heuristic patterns, conversation history,
   and Main-Model LLM classification so "show me...", follow-ups, and regeneration requests
   always trigger the real specialist model).
2. Mid-Response Handoff Interceptor (prevents the Main Model from ever roleplaying fake
   "Initiating Image Synthesis" or `via.placeholder.com` links—automatically intercepting
   and executing the real Apple Metal MPS Diffusion Specialist).
3. Prompt Translation for Specialist Models (Coding, Diffusion, Reasoning).
4. Unified Memory Unload -> Specialist Execution -> Main Model Reload Lifecycle.
5. Model Sanity Check with Main-Model Error Collection & Natural Language Diagnosis.
"""

import asyncio
import json
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .database import (
    add_memory,
    add_message,
    add_sanity_log,
    add_task,
    count_feedback_since,
    delete_task,
    get_chat_thread,
    get_gallery_image,
    get_learned_preferences,
    get_image_description,
    get_track_summary,
    get_video_summary,
    get_settings,
    get_user_profile,
    list_chat_threads,
    list_feedback,
    list_memories,
    list_messages,
    list_tasks,
    list_user_profiles,
    register_image,
    register_track,
    register_video,
    ACTING_PROFILE,
    may_delete_item,
    save_learned_preferences,
    save_image_analysis,
    toggle_task,
    update_chat_thread,
    update_user_profile,
)
from .jobs import job_tracker, video_units
from .runtime_manager import GENERATED_DIR, runtime_manager


_HEAVY_LABELS = {
    "video": "a video",
    "music": "a song",
    "diffusion": "an image",
    "coding": "a coding task",
    "reasoning": "a deep-reasoning task",
}


class PixelBroOrchestrator:
    def __init__(self) -> None:
        # Async callables `(image_dict)` notified when a gallery image's analysis changes.
        self.gallery_listeners: List[Callable[[Dict[str, Any]], Any]] = []
        self._images_in_analysis: set = set()
        self._preference_lock = asyncio.Lock()
        # Async callables `(learned_prefs_dict)` notified when the learned preference guide changes.
        self.preference_listeners: List[Callable[[Dict[str, Any]], Any]] = []

    # Ratings needed (new or changed since the last synthesis) before the guide is rebuilt automatically.
    PREFERENCE_UPDATE_EVERY = 3

    def maybe_update_preferences(self) -> None:
        if runtime_manager.heavy_task_running():
            return  # picked up by the next rating once the main model is back
        prefs = get_learned_preferences()
        if count_feedback_since(prefs.get("updated_at", 0)) >= self.PREFERENCE_UPDATE_EVERY:
            asyncio.create_task(self.synthesize_preferences())

    async def synthesize_preferences(self) -> Dict[str, Any]:
        """
        Distills thumbs-up / thumbs-down feedback from all users into a short global style guide that is
        injected into the Main Model's system prompt (in-context preference learning; weights are not changed).
        """
        async with self._preference_lock:
            rows = list_feedback(limit=60)
            if not rows:
                result = save_learned_preferences("", 0)
            else:
                def example(r: Dict[str, Any]) -> str:
                    note = f"\n  User's note: {r['comment']}" if r.get("comment") else ""
                    return (
                        f"- PROMPT: {(r.get('prompt_text') or '')[:300]}\n"
                        f"  REPLY: {(r.get('response_text') or '')[:700]}{note}"
                    )

                liked = [example(r) for r in rows if r["rating"] > 0][:20]
                disliked = [example(r) for r in rows if r["rating"] < 0][:20]
                current = get_learned_preferences().get("guide", "")
                instruction = (
                    "You maintain a style guide for PixelBro, an AI assistant, based on how users rated its replies.\n"
                    "Study what the LIKED replies have in common and what the DISLIKED replies did wrong, and weigh any user notes heavily.\n"
                    "Write 4-10 short, actionable bullet points (each starting with '- ') describing how PixelBro should respond "
                    "to everyone: tone, length, structure, humor, accuracy habits, things to avoid.\n"
                    "Only include preferences supported by the examples. Do not mention specific users, facts or topics from the examples. "
                    "Reply with the bullet list only.\n\n"
                    f"CURRENT GUIDE (refine it, keep what still holds):\n{current or '(none yet)'}\n\n"
                    f"LIKED REPLIES:\n{chr(10).join(liked) or '(none)'}\n\n"
                    f"DISLIKED REPLIES:\n{chr(10).join(disliked) or '(none)'}"
                )
                main_cfg = get_settings()["models"]["main"]
                res = await runtime_manager.generate_chat(
                    "main",
                    main_cfg,
                    [{"role": "user", "content": instruction}],
                    keep_alive=get_settings()["memory_management"].get("main_keep_alive", "30m"),
                    temperature=0.3,
                    silent_bus=True,
                )
                if not res.get("ok"):
                    return {"ok": False, "error": res.get("error", "Preference synthesis failed.")}
                bullets = [ln.strip() for ln in (res.get("content") or "").splitlines() if ln.strip().startswith(("-", "*", "•"))]
                guide = "\n".join("- " + b.lstrip("-*• ").strip() for b in bullets[:10])
                if not guide:
                    return {"ok": False, "error": "The Main Model did not return a usable guide."}
                result = save_learned_preferences(guide, len(rows))
            for listener in list(self.preference_listeners):
                try:
                    out = listener(result)
                    if asyncio.iscoroutine(out):
                        await out
                except Exception:
                    pass
            return {"ok": True, "preferences": result}

    def _describe_image_for_history(self, meta: Dict[str, Any]) -> str:
        """History stand-in for a generated image, including PixelBro's own vision read-out when available."""
        if meta.get("image_deleted"):
            return "[An image was generated for the user here; it has since been deleted from the gallery.]"
        desc = get_image_description(meta.get("image_url", ""))
        if desc:
            return f"[An image was generated for the user here. PixelBro looked at it and saw: {desc}]"
        return "[An image was generated for the user here.]"

    async def analyze_gallery_image(self, image_id: str, silent_bus: bool = True) -> Dict[str, Any]:
        """Runs the Main Model's vision over a gallery image and stores the description + tags."""
        image = get_gallery_image(image_id)
        if not image:
            return {"ok": False, "error": "Image not found."}
        if image_id in self._images_in_analysis:
            return {"ok": False, "error": "This image is already being analyzed."}
        self._images_in_analysis.add(image_id)
        try:
            main_cfg = get_settings()["models"]["main"]
            res = await runtime_manager.describe_image(
                GENERATED_DIR / image_id,
                main_cfg,
                context_prompt=image.get("prompt", ""),
                silent_bus=silent_bus,
            )
            if not res.get("ok"):
                return res
            save_image_analysis(image_id, res["description"], res.get("tags", []), res.get("model_id", ""))
            updated = get_gallery_image(image_id) or image
            for listener in list(self.gallery_listeners):
                try:
                    out = listener(updated)
                    if asyncio.iscoroutine(out):
                        await out
                except Exception:
                    pass
            return {"ok": True, "image": updated}
        finally:
            self._images_in_analysis.discard(image_id)

    def _classify_intent_heuristic(self, prompt: str, recent_messages: Optional[List[Dict[str, Any]]] = None) -> Optional[str]:
        """
        Fast multi-turn pattern detector for explicit commands, "show me..." visual prompts,
        and conversational follow-ups / regeneration requests.
        Returns `"diffusion"`, `"coding"`, `"reasoning"`, or `None` (to let the LLM Context Router decide).
        """
        p = prompt.lower().strip()
        recent = recent_messages or []

        # 0. Negations / complaints about images or plain task/story requests are never image requests
        if re.search(
            r"\b(enough|stop|no\s+more|don'?t|do\s+not|without|too\s+many|quit)\b.*\b(image|images|picture|pictures|photo|photos|art|stapler|drawing|drawings)\b",
            p,
        ):
            return "main"

        # 1. Explicit slash commands
        if re.search(r"^/(image|imagine|draw|render)\b", p):
            return "diffusion"
        if re.search(r"^/code\b", p):
            return "coding"
        if re.search(r"^/reason\b", p):
            return "reasoning"

        # 1a. Video clips (LTX-2.3). Asking to find/watch/recommend an existing video stays a text request.
        if re.search(r"^/(video|clip|animate)\b", p):
            return "video"
        about_existing_video = re.search(
            r"\b(recommend|suggest|find|watch|youtube|tiktok|link\s+to|search\s+for|summari[sz]e|transcribe)\b.{0,40}\b(video|clip|movie|film)\b", p
        )
        if not about_existing_video:
            video_patterns = [
                r"\b(make|create|generate|render|produce|film|shoot|animate)\b.{0,60}\b(video|clip|animation|short\s+film|movie|footage|gif)\b",
                r"\b(video|clip|animation|footage)\s+(of|showing|where|in\s+which|about)\b",
                r"^(?:please\s+)?(?:(?:pixelbro|jarvis)[,\s]+)?animate\b",
            ]
            for pat in video_patterns:
                if re.search(pat, p):
                    return "video"

        # 1b. Songs with sung lyrics (ACE-Step). "Just the lyrics" stays a text request.
        if re.search(r"^/(song|music|sing)\b", p):
            return "music"
        about_existing_music = re.search(
            r"\b(recommend|suggest|find|identify|who\s+sings|what\s+song|which\s+song|name\s+(a|the|that)\s+song|lyrics\s+(to|of)|playlist)\b", p
        )
        if not about_existing_music and not re.search(r"\b(just|only)\s+(the\s+)?lyrics\b|\blyrics\s+only\b", p):
            music_patterns = [
                r"\b(make|create|generate|compose|produce|record|sing|write\s+and\s+sing|play\s+me)\b.{0,60}\b(song|track|tune|jingle|anthem|ballad|rap|beat|melody|music|lullaby|serenade)\b",
                r"^(?:please\s+)?(?:(?:pixelbro|jarvis)[,\s]+)?(?:an?\s+)?(song|jingle|anthem|ballad|rap|lullaby)\s+(about|called|titled|dedicated)\b",
                r"\bsing\s+(me\s+)?(a|an|something)\b",
            ]
            for pat in music_patterns:
                if re.search(pat, p):
                    return "music"

        # 2. Direct & implicit visual / image generation requests (including "show me...", "visualize...", "depict...")
        diffusion_patterns = [
            r"\b(create|generate|draw|render|make|paint|design|synthesize|sketch|illustrate|depict|visualize|envision|picture)\b.*\b(image|picture|photo|photograph|artwork|illustration|wallpaper|icon|logo|poster|scene|concept|blueprint|portrait|landscape|visual|interpretation|version)\b",
            r"\b(image|picture|photo|photograph|artwork|illustration|portrait|landscape|rendering|visualization)\s+(of|for|showing|depicting)\b",
            r"\b(show\s+me|let\s+me\s+see|can\s+i\s+see|fetch\s+me|give\s+me)\s+(an?\s+|the\s+)?(image|picture|photo|visual|visualization|rendering|art|artwork|illustration|creative\s+interpretation|interpretation)\b",
            # "Show me a/an/the [visual subject]" (excluding non-visual like "show me my tasks/schedule/code/settings")
            r"^(?:please\s+)?(?:(?:pixelbro|jarvis)[,\s]+)?(?:can\s+you\s+|could\s+you\s+)?(?:show\s+me|visualize|draw|paint|illustrate|sketch|render|depict)\s+(?!my\s+tasks|my\s+to-?do|my\s+schedule|my\s+memories|the\s+code|how\s+to|why\b|what\s+time)(.+)",
            r"\b(photorealistic|octane render|cinematic lighting|8k resolution|4k resolution|unreal engine|concept art|oil painting|watercolor|digital art)\b",
            r"\b(stands dramatically|bathed in the soft|golden light of twilight|casting long shadows|overgrown with)\b",
        ]
        for pat in diffusion_patterns:
            if re.search(pat, p):
                return "diffusion"

        # 3. Regeneration / retry / complaint / modification follow-up detection using conversation history
        regen_or_followup_patterns = [
            r"\b(regenerate|re-?generate|try\s+again|do\s+it\s+again|another\s+one|one\s+more|redo|re-?do|re-?render|render\s+it|generate\s+it|draw\s+it|make\s+it|show\s+it)\b",
            r"\b(no\s+image\s+was\s+generated|where\s+is\s+the\s+image|didn'?t\s+generate|that\s+doesn'?t\s+work|actually\s+generate|real\s+image|not\s+a\s+placeholder)\b",
            r"^(?:nope|nah|wrong|bad|try\s+harder|do\s+it\s+for\s+real|yes\s+please|yes\s+generate|go\s+ahead)\b",
        ]
        is_followup_trigger = any(re.search(pat, p) for pat in regen_or_followup_patterns)

        # Also check if the previous assistant message asked "Would you like me to generate an image...?"
        last_assistant_msg = ""
        last_Visual_topic_in_history = False
        # Only the immediately preceding assistant turn counts as "visual topic" for follow-ups
        for m in reversed(recent[-6:]):
            content_l = (m.get("content") or "").lower()
            meta = m.get("metadata") or {}
            if not last_assistant_msg and m.get("role") == "assistant":
                last_assistant_msg = content_l
                if meta.get("target_slot") == "diffusion":
                    last_Visual_topic_in_history = True
                break

        if last_assistant_msg and (
            "to your to-do list" in last_assistant_msg
            or "to the to-do list" in last_assistant_msg
            or "to your task list" in last_assistant_msg
        ):
            if re.search(r"^(?:yes|yeah|yep|sure|ok|okay|please|do it|add it|go ahead|affirmative|certainly)\b", p):
                return "main"

        if re.search(r"\b(add\s+(?:a\s+)?(?:new\s+)?task|to-?do\s+list|task\s+list|remind\s+me\s+to|remove\s+(?:the\s+)?.*task)\b", p):
            return "main"

        if last_assistant_msg and (
            "would you like me to generate an image" in last_assistant_msg
            or "creative interpretation of this concept" in last_assistant_msg
        ):
            # If user isn't explicitly switching topics (like "tell me what I have to do today"), route to diffusion!
            if not re.search(r"\b(what\s+i\s+have\s+to\s+do|my\s+tasks|to-?do|schedule|briefing|remind\s+me)\b", p):
                return "diffusion"

        if is_followup_trigger and last_Visual_topic_in_history:
            if not re.search(r"\b(what\s+i\s+have\s+to\s+do|my\s+tasks|to-?do|schedule|briefing|remind\s+me)\b", p):
                return "diffusion"

        # 4. Coding / Software Engineering triggers
        coding_patterns = [
            r"\b(write|build|create|code|develop|implement|debug|refactor|program)\b.*\b(app|application|script|function|class|website|api|server|algorithm|component|code|python|swift|javascript|typescript|rust|html|css|sql)\b",
            r"```",
        ]
        for pat in coding_patterns:
            if re.search(pat, p):
                return "coding"

        # 5. Deep reasoning triggers (philosophy, ethics, logic, multi-perspective evaluation, mathematical proofs)
        reasoning_patterns = [
            r"\b(ethical\s+frameworks?|moral\s+frameworks?|deontolog(?:ical|y)|consequentialis[mt]|utilitarian(?:ism)?|virtue\s+ethics|ethics\s+of|moral\s+philosophy|philosophical\s+(?:analysis|inquiry|review|evaluation|frameworks?)|philosophy\s+of)\b",
            r"\b(review|analyze|evaluate|critique|examine|assess)\b.*\b(ethical|moral|philosophical|epistemolog|metaphysic|axiolog|normative)\b",
            r"\b(prove|derive|step[\s-]by[\s-]step\s+(?:proof|solution|reasoning|derivation)|mathematical\s+proof|logic\s+puzzle|game\s+theory|formal\s+verification|syllogism|logical\s+fallac|epistemolog|metaphysic)\b",
            r"\b(decision\s+matrix|weigh\s+(?:the\s+)?trade-?offs|strategic\s+analysis|causal\s+inference|counter-?argument|dialectic)\b",
            r"\b(deep\s+reasoning|deep\s+reason|chain[\s-]of[\s-]thought|rigorous\s+analysis)\b",
        ]
        for pat in reasoning_patterns:
            if re.search(pat, p):
                return "reasoning"

        # 6. Task Execution / Continuation follow-ups (e.g. "Proceed with that task right now", "Execute that task")
        if re.search(r"\b(proceed\s+with|execute|work\s+on|carry\s+out|tackle|start\s+on|fulfill|do)\s+(?:that|the|my|this)\s+task\b", p):
            ref_task_text = ""
            for m in reversed(recent[-6:]):
                c = m.get("content") or ""
                # Look for TASK ADDED: "..." or added "..." to your to-do list
                m_task = re.search(r'(?:task\s+added|added|task)\s*[:"]\s*([^"\n\r]{4,120})["\.]?', c, re.IGNORECASE)
                if m_task:
                    ref_task_text = m_task.group(1).strip()
                    break
            if not ref_task_text:
                try:
                    pending_tasks = [t for t in list_tasks() if not t.get("completed")]
                    if pending_tasks:
                        ref_task_text = pending_tasks[-1].get("title", "")
                except Exception:
                    pass

            if ref_task_text:
                ref_lower = ref_task_text.lower()
                for pat in reasoning_patterns:
                    if re.search(pat, ref_lower):
                        return "reasoning"
                for pat in coding_patterns:
                    if re.search(pat, ref_lower):
                        return "coding"
                for pat in diffusion_patterns:
                    if re.search(pat, ref_lower):
                        return "diffusion"

        return None

    async def classify_intent_with_llm(
        self,
        user_prompt: str,
        recent_messages: List[Dict[str, Any]],
        main_cfg: Dict[str, Any],
    ) -> str:
        """
        Uses the Main Model (`qwen2.5:7b-instruct`) with recent conversation context
        to classify ambiguous prompts into `main`, `diffusion`, `coding`, or `reasoning`.
        """
        p = user_prompt.lower().strip()
        # Fast-path obvious daily life / chat queries (excluding task execution follow-ups!)
        if not re.search(r"\b(proceed|execute|work\s+on|do|run|fulfill)\b.*\btask\b", p) and re.search(
            r"\b(what\s+i\s+have\s+to\s+do|my\s+tasks|to-?do|remind\s+me|remember\s+that|schedule|briefing|status\s+report|who\s+are\s+you|how\s+are\s+you|hello|hi\s+pixelbro|hey\s+pixelbro)\b",
            p,
        ):
            return "main"

        # Build compact 4-turn history snippet for context
        snippet_lines = []
        for m in recent_messages[-5:]:
            role = m.get("role", "user").upper()
            if (m.get("metadata") or {}).get("target_slot") == "diffusion":
                snippet_lines.append(f"{role}: [an image was generated]")
                continue
            if (m.get("metadata") or {}).get("target_slot") == "music":
                snippet_lines.append(f"{role}: [a song was generated]")
                continue
            if (m.get("metadata") or {}).get("target_slot") == "video":
                snippet_lines.append(f"{role}: [a video was generated]")
                continue
            text = (m.get("content") or "")[:220].replace("\n", " ")
            snippet_lines.append(f"{role}: {text}")
        history_block = "\n".join(snippet_lines)

        router_sys = (
            "You are PixelBro's Intent Classifier. Analyze the recent conversation and the user's latest message, "
            "and respond with ONLY ONE WORD from this list: DIFFUSION, VIDEO, MUSIC, CODING, REASONING, or MAIN.\n\n"
            "Classification Rules:\n"
            "- Choose REASONING if the user wants deep intellectual analysis, complex problem solving, philosophical or ethical inquiry, "
            "review of ethical/moral frameworks, multi-perspective critiques, decision trade-offs, formal logic, mathematical proofs, "
            "or step-by-step rigorous reasoning. If the user asks to 'proceed with that task' or 'execute that task', look at the task "
            "being referenced in the conversation: if that task is an ethical review, analysis, or reasoning task, choose REASONING!\n"
            "- Choose CODING if the user wants software code, programming, scripts, debugging, or technical implementation (or asks to proceed with a coding task).\n"
            "- Choose DIFFUSION ONLY if the latest message asks for an image, drawing, painting, or visual render to be created or regenerated.\n"
            "- Choose VIDEO ONLY if the latest message asks for a video clip, animation or moving footage to be created or regenerated.\n"
            "- Choose MUSIC ONLY if the latest message asks for a song, track, jingle or other music to be created or regenerated as audio.\n"
            "- Choose MAIN for everyday conversation, chit-chat, simple direct questions, status briefings, or adding/listing tasks and reminders.\n\n"
            "Output ONLY the single word (DIFFUSION, VIDEO, MUSIC, CODING, REASONING, or MAIN)."
        )

        res = await runtime_manager.generate_chat(
            slot_name="main",
            slot_cfg=main_cfg,
            messages=[
                {"role": "system", "content": router_sys},
                {
                    "role": "user",
                    "content": f"Recent Conversation:\n{history_block}\n\nLatest User Message: {user_prompt}\n\nClassification (1 word):",
                },
            ],
            keep_alive="10m",
            temperature=0.0,
        )
        if res.get("ok"):
            ans = res.get("content", "").strip().upper()
            if "VIDEO" in ans:
                return "video"
            if "DIFFUSION" in ans or "IMAGE" in ans:
                return "diffusion"
            if "MUSIC" in ans or "SONG" in ans:
                return "music"
            if "CODING" in ans or "CODE" in ans:
                return "coding"
            if "REASONING" in ans or "REASON" in ans:
                return "reasoning"
        return "main"

    def _clean_task_title(self, raw_title: str) -> str:
        t = raw_title.strip()
        # Strip leading connectors like "titled", "called", ",", ":"
        t = re.sub(r"^(?:to the list\s*(?:,\s*|\.\s*|:\s*|titled\s+|called\s+)?|titled\s+|called\s+|:\s*|,\s*)", "", t, flags=re.IGNORECASE).strip()
        # Strip leading "I want to " if following "I wish to add a new task to the list. I want to ..."
        t = re.sub(r"^i\s+want\s+to\s+", "", t, flags=re.IGNORECASE).strip()
        # Strip trailing "to my to-do list" / "to the task list"
        t = re.sub(r"\s+(?:to\s+(?:my|the)\s+(?:to-?do|task)\s+list|on\s+(?:my|the)\s+(?:to-?do|task)\s+list)\.?$", "", t, flags=re.IGNORECASE).strip()
        t = t.strip().strip('"').strip("'").strip("“").strip("”").rstrip(".")
        return t[:180]

    def _add_task_deduped(
        self, title: str, category: str = "PixelBro Chat", priority: Optional[str] = None, due_date: str = "Today"
    ) -> Optional[Dict[str, Any]]:
        clean = self._clean_task_title(title)
        if not clean or len(clean) < 2:
            return None
        existing = list_tasks()
        for t in existing:
            if not t.get("completed") and t.get("title", "").strip().lower() == clean.lower():
                return None
        prio = priority or ("high" if any(w in clean.lower() for w in ["urgent", "asap", "important", "critical"]) else "normal")
        return add_task(title=clean, category=category, priority=prio, due_date=due_date)

    def _remove_or_complete_matching_task(
        self, query_text: str, complete_only: bool = False
    ) -> Optional[Dict[str, Any]]:
        q = self._clean_task_title(query_text).lower()
        q = re.sub(r"\b(task|from\s+the\s+list|from\s+my\s+to-?do\s+list|to-?do)\b", "", q).strip()
        if len(q) < 3:
            return None
        existing = list_tasks()
        words = [w for w in re.findall(r"[a-z0-9]{3,}", q) if w not in ("the", "and", "for", "that", "this", "with")]
        for t in existing:
            title_l = (t.get("title") or "").lower()
            if q in title_l or title_l in q or (words and all(w in title_l for w in words[:2])):
                if complete_only:
                    return toggle_task(t["id"], completed=True)
                # Asking PixelBro to remove a task follows the same rule as the delete button
                acting = ACTING_PROFILE.get()
                if acting and not may_delete_item(t.get("created_by") or "", acting, False):
                    return None
                delete_task(t["id"])
                return t
        return None

    def _extract_life_actions(
        self,
        prompt: str,
        prior_messages: Optional[List[Dict[str, Any]]] = None,
        category: str = "PixelBro Chat",
    ) -> List[Dict[str, Any]]:
        """
        Detects if the user asked PixelBro to add/remove/complete a task, confirmed a task PixelBro offered
        to add ("Yes", "Sure", "Do it"), or asked PixelBro to save a persistent memory.
        """
        actions: List[Dict[str, Any]] = []
        p_clean = prompt.strip()
        p_low = p_clean.lower()
        recent = prior_messages or []

        # 1. Check if the user is confirming ("Yes", "Sure", "Do it", "Please") a task proposed by PixelBro in the previous turn!
        if re.search(
            r"^(?:yes|yeah|yep|yup|sure|ok|okay|please|do it|add it|go ahead|affirmative|certainly|absolutely|yes please|please do)\b",
            p_low,
        ):
            for m in reversed(recent[-4:]):
                if m.get("role") == "assistant":
                    a_text = m.get("content") or ""
                    # Look for: Would you like me to add "X" to your To-Do list? / Do you require me to add "X" to your To-Do list?
                    prop_match = re.search(
                        r"(?:add|adding|include|put)\s+[\"“']([^\"”']{3,140})[\"”']\s+(?:to|on)\s+(?:your\s+|the\s+)?(?:to-?do|task)\s*list",
                        a_text,
                        re.IGNORECASE,
                    )
                    if prop_match:
                        created = self._add_task_deduped(prop_match.group(1), category=category)
                        if created:
                            actions.append({"type": "task_added", "item": created})
                        break

        # 2. Direct task addition patterns (covering "add a new task to the list, ...", "add a task titled ...", "remind me to ...", "add '...' to my to-do list")
        add_patterns = [
            r"(?:i\s+wish\s+to\s+|please\s+|can\s+you\s+|could\s+you\s+)?add\s+(?:a\s+)?(?:new\s+)?task(?:\s+to\s+(?:the|my)\s+(?:to-?do\s+)?list)?(?:\s+titled|\s+called)?[\s,:.\-]+(.+)",
            r"(?:remind\s+me\s+to|put\s+on\s+my\s+to-?do\s+list:?|add\s+to\s+(?:my\s+|the\s+)?(?:to-?do|task)\s+list:?|todo:?|new\s+task:?)\s+(.+)",
            r"(?:please\s+|can\s+you\s+)?add\s+[\"“']([^\"”']{3,140})[\"”']\s+to\s+(?:my\s+|the\s+)?(?:to-?do|task)\s+list",
        ]
        if not actions:
            for pat in add_patterns:
                m_add = re.search(pat, p_clean, re.IGNORECASE)
                if m_add:
                    created = self._add_task_deduped(m_add.group(1), category=category)
                    if created:
                        actions.append({"type": "task_added", "item": created})
                    break

        # 3. Direct task removal / deletion patterns ("remove the running around kfc task", "delete task ...")
        rem_match = re.search(
            r"(?:remove|delete|scratch|take\s+off|cancel)\s+(?:the\s+)?(.+?)(?:\s+task|\s+from\s+(?:my|the)\s+(?:to-?do|task)\s+list)$",
            p_clean,
            re.IGNORECASE,
        )
        if rem_match:
            removed = self._remove_or_complete_matching_task(rem_match.group(1), complete_only=False)
            if removed:
                actions.append({"type": "task_removed", "item": removed})

        # 4. Direct task completion patterns ("mark ... as done", "complete the ... task")
        comp_match = re.search(
            r"(?:complete|check\s+off|mark\s+as\s+(?:done|complete|completed)|finish)\s+(?:the\s+)?(.+?)(?:\s+task)?$",
            p_clean,
            re.IGNORECASE,
        )
        if comp_match:
            completed = self._remove_or_complete_matching_task(comp_match.group(1), complete_only=True)
            if completed:
                actions.append({"type": "task_completed", "item": completed})

        # 5. Memory vault patterns
        mem_match = re.search(
            r"(?:remember that|please remember|save to memory:?|note that)\s+(.+)",
            p_clean,
            re.IGNORECASE,
        )
        if mem_match:
            mem_text = mem_match.group(1).strip()
            created_mem = add_memory(content=mem_text, tag="user_fact")
            actions.append({"type": "memory_added", "item": created_mem})

        return actions

    def _sync_life_actions_from_assistant_reply(
        self,
        reply_text: str,
        existing_actions: List[Dict[str, Any]],
        category: str = "PixelBro Chat",
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """
        Zero-Miss Guarantee:
        1. Executes and strips any explicit `<ADD_TASK>...</ADD_TASK>`, `<REMOVE_TASK>...</REMOVE_TASK>`,
           `<COMPLETE_TASK>...</COMPLETE_TASK>`, or `<ADD_MEMORY>...</ADD_MEMORY>` tags emitted by the LLM.
        2. Also inspects plain-English confirmations in PixelBro's reply (e.g. `I've added "Research Chupacabra Safety Protocols" to your To-Do list`
           or `"Investigate Historical Unicorn Horn Pricing" has been added to your To-Do list`) and ensures the task is
           actually inserted into SQLite (`tasks` table) even if the user prompt was an ambiguous follow-up!
        """
        if not reply_text:
            return reply_text, existing_actions

        cleaned_reply = reply_text
        actions = list(existing_actions)

        # A. Explicit XML tool tags from LLM
        for m in re.finditer(r"<ADD_TASK(?:\s+priority=[\"']([^\"']+)[\"'])?[^>]*>([\s\S]+?)</ADD_TASK>", cleaned_reply, re.IGNORECASE):
            prio = (m.group(1) or "normal").lower()
            t_title = m.group(2).strip()
            created = self._add_task_deduped(t_title, category=category, priority=prio)
            if created:
                actions.append({"type": "task_added", "item": created})
        cleaned_reply = re.sub(r"<ADD_TASK[^>]*>[\s\S]+?</ADD_TASK>", "", cleaned_reply, flags=re.IGNORECASE).strip()

        for m in re.finditer(r"<REMOVE_TASK>([\s\S]+?)</REMOVE_TASK>", cleaned_reply, re.IGNORECASE):
            removed = self._remove_or_complete_matching_task(m.group(1).strip(), complete_only=False)
            if removed:
                actions.append({"type": "task_removed", "item": removed})
        cleaned_reply = re.sub(r"<REMOVE_TASK>[\s\S]+?</REMOVE_TASK>", "", cleaned_reply, flags=re.IGNORECASE).strip()

        for m in re.finditer(r"<COMPLETE_TASK>([\s\S]+?)</COMPLETE_TASK>", cleaned_reply, re.IGNORECASE):
            comp = self._remove_or_complete_matching_task(m.group(1).strip(), complete_only=True)
            if comp:
                actions.append({"type": "task_completed", "item": comp})
        cleaned_reply = re.sub(r"<COMPLETE_TASK>[\s\S]+?</COMPLETE_TASK>", "", cleaned_reply, flags=re.IGNORECASE).strip()

        for m in re.finditer(r"<ADD_MEMORY>([\s\S]+?)</ADD_MEMORY>", cleaned_reply, re.IGNORECASE):
            mem_item = add_memory(content=m.group(1).strip(), tag="user_fact")
            actions.append({"type": "memory_added", "item": mem_item})
        cleaned_reply = re.sub(r"<ADD_MEMORY>[\s\S]+?</ADD_MEMORY>", "", cleaned_reply, flags=re.IGNORECASE).strip()

        # B. Plain-English reply interceptor (in case the model wrote "I've added 'X' to your To-Do list" without XML tags!)
        # Make sure we don't match questions like 'Would you like me to add "X" to your To-Do list?'
        english_added_patterns = [
            r"(?:i\s+have|i've|i\s+just)\s+added\s+(?:the\s+task\s+)?[\"“']([^\"”']{3,140})[\"”']\s+to\s+(?:your\s+|the\s+)?(?:to-?do|task)\s*list",
            r"[\"“']([^\"”']{3,140})[\"”']\s+has\s+been\s+added\s+to\s+(?:your\s+|the\s+)?(?:to-?do|task)\s*list",
            r"added\s+[\"“']([^\"”']{3,140})[\"”']\s+to\s+(?:your\s+|the\s+)?(?:to-?do|task)\s*list\s*(?:for\s+you|\.|,|!)",
        ]
        for pat in english_added_patterns:
            for m_eng in re.finditer(pat, cleaned_reply, re.IGNORECASE):
                candidate_title = m_eng.group(1).strip()
                created = self._add_task_deduped(candidate_title, category=category)
                if created:
                    actions.append({"type": "task_added", "item": created})

        english_removed_patterns = [
            r"(?:i\s+have|i've)\s+removed\s+(?:the\s+task\s+)?[\"“']([^\"”']{3,140})[\"”']\s+from\s+(?:your\s+|the\s+)?(?:to-?do|task)\s*list",
            r"[\"“']([^\"”']{3,140})[\"”']\s+has\s+been\s+removed\s+from\s+(?:your\s+|the\s+)?(?:to-?do|task)\s*list",
        ]
        for pat in english_removed_patterns:
            for m_rem in re.finditer(pat, cleaned_reply, re.IGNORECASE):
                removed = self._remove_or_complete_matching_task(m_rem.group(1).strip(), complete_only=False)
                if removed:
                    actions.append({"type": "task_removed", "item": removed})

        return cleaned_reply, actions

    def _apply_instant_profile_signals(
        self, prompt: str, profile: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Immediately detects explicit user self-identification, preferred name/honorific changes,
        or direct personal facts/tone cues in the prompt and updates the active User Profile before PixelBro replies.
        """
        if not profile or not profile.get("profile_id"):
            return {"updated": False, "profile": profile, "new_traits": []}

        pid = profile["profile_id"]
        p_clean = prompt.strip()
        new_name: Optional[str] = None
        new_hon: Optional[str] = None
        new_directive: Optional[str] = None
        traits = list(profile.get("learned_traits") or [])
        added_traits: List[str] = []

        # Names/honorifics are ONLY changed by explicit "refer to me as / call me / address me as" commands.
        # Statements like "this is so complicated" or "my name is..." must never rename the user.

        # 2. Detect "Call me X" / "Address me as X"
        call_match = re.search(
            r"\b(?:refer\s+to\s+me\s+as|address\s+me\s+as)\s+([a-zA-Z0-9 _.-]{2,26}?)(?:[.,!?;]|$)",
            p_clean,
            re.IGNORECASE,
        )
        if call_match:
            chosen_hon = call_match.group(1).strip().strip('"').strip("'")
            if chosen_hon:
                new_hon = chosen_hon
                new_name = chosen_hon
                trait_str = f"Prefers to be addressed as '{chosen_hon}'"
                if trait_str not in traits:
                    traits.append(trait_str)
                    added_traits.append(trait_str)

        # 3. Detect explicit response-style / tone preferences ("be sarcastic with me", "stop lecturing me", "roast me")
        if re.search(r"\b(understand.*humor|understand.*sarcasm|ok dad|stop lecturing|play along|roast me|be sarcastic|match my humor)\b", p_clean, re.IGNORECASE):
            new_directive = (
                f"Address as '{new_hon or profile.get('honorific', 'Sir')}'. "
                "Respond with sharp, dry, playful PixelBro wit and sarcasm! Play along with jokes and absurd hypotheticals instead of giving literal or parental lectures."
            )
            trait_str = "Appreciates dry sarcasm and witty banter; dislikes literal/parental lectures"
            if trait_str not in traits:
                traits.append(trait_str)
                added_traits.append(trait_str)

        # 4. Detect personal preferences ("I love ...", "I like ...", "My favorite ... is ...", "I work as ...")
        pref_match = re.search(
            r"\b(?:i really love|i love|my favorite [a-z]+ is|i work as a|i am a professional)\s+([^.,!?\n]{3,65})",
            p_clean,
            re.IGNORECASE,
        )
        if pref_match:
            fact = f"Personal note: {pref_match.group(0).strip()}"
            if fact not in traits:
                traits.append(fact)
                added_traits.append(fact)

        updated_prof = update_user_profile(
            profile_id=pid,
            display_name=new_name,
            honorific=new_hon,
            response_directive=new_directive,
            learned_traits=traits[-15:],
            increment_interactions=1,
        )
        return {
            "updated": bool(new_name or new_hon or new_directive or added_traits),
            "profile": updated_prof or profile,
            "new_traits": added_traits,
        }

    async def evolve_user_profile_background(
        self,
        profile_id: str,
        user_prompt: str,
        assistant_reply: str,
        main_cfg: Dict[str, Any],
        on_profile_updated: Optional[Callable[[Dict[str, Any]], Any]] = None,
        chat_id: str = "chat-main",
    ) -> None:
        """
        Runs asynchronously after PixelBro responds so there is zero added latency to chat.
        Skipped while a heavy task has the main model unloaded (it would only compete for memory).
        Locked (private) chats are never mined: dossiers are visible to every paired device.
        Uses the Main Model to analyze the user's message, extract any new personality/humor/interest traits,
        and refine the user's `bio_summary`, `humor_and_tone`, and `response_directive`.
        """
        if runtime_manager.heavy_task_running():
            return
        try:
            thread = get_chat_thread(chat_id)
            # Temporary chats leave no trace. Locked chats do refine the person's own dossier (only they and
            # the Host can read it) but never the public summary other household members see.
            if thread and thread.get("is_ephemeral"):
                return
            shared_chat = not (thread and thread.get("is_locked"))
            profile = get_user_profile(profile_id)
            if not profile:
                return

            # Skip trivial 1-word acknowledgements unless substantial
            if len(user_prompt.strip()) < 6:
                return

            existing_traits = profile.get("learned_traits") or []
            sys_prompt = (
                "You are PixelBro's Behavioral & Psychological Profiling Engine.\n"
                "Analyze the user's latest message alongside their current profile dossier, and return ONLY valid JSON "
                "(no markdown fences, no commentary) with these keys:\n"
                "{\n"
                '  "new_trait": "A single concise observation (max 12 words) about their personality, sense of humor, running gags, interests, or preferences revealed in this message, OR empty string if nothing new",\n'
                '  "humor_and_tone": "Updated 5-12 word description of how this user communicates (e.g. \'Heavy sarcasm, deadpan absurdist humor & witty banter\')",\n'
                '  "bio_summary": "Updated 2-sentence dossier describing who this user is, their vibe/humor, and what they talk to PixelBro about",\n'
                '  "response_directive": "Clear instruction for how PixelBro should respond to this specific user (tone, level of wit/sarcasm, what to avoid)"'
                + (
                    ',\n  "public_summary": "1-2 friendly sentences other household members may read: interests and vibe only, '
                    'nothing personal, private or sensitive"\n'
                    if shared_chat
                    else "\n"
                )
                + "}"
            )
            user_ctx = (
                f"Current Profile Name: {profile.get('display_name')} (Honorific: {profile.get('honorific')})\n"
                f"Current Role: {profile.get('role_relation')}\n"
                f"Current Humor/Tone: {profile.get('humor_and_tone')}\n"
                f"Current Bio Dossier: {profile.get('bio_summary')}\n"
                + (f"Current Public Summary: {profile.get('public_summary') or ''}\n" if shared_chat else "")
                + f"Current Response Directive: {profile.get('response_directive')}\n"
                f"Existing Learned Traits: {json.dumps(existing_traits)}\n\n"
                f"Latest Message from this User: {user_prompt}\n"
                f"PixelBro Reply: {assistant_reply[:240]}\n\n"
                f"Output JSON:"
            )

            res = await runtime_manager.generate_chat(
                slot_name="main",
                slot_cfg=main_cfg,
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_ctx},
                ],
                keep_alive="15m",
                temperature=0.2,
                silent_bus=True,
            )
            if not res.get("ok") or not res.get("content"):
                return

            raw = res["content"].strip()
            json_match = re.search(r"\{[\s\S]*\}", raw)
            if not json_match:
                return

            parsed = json.loads(json_match.group(0))
            new_trait = (parsed.get("new_trait") or "").strip()
            traits_list = list(existing_traits)
            if new_trait and len(new_trait) > 4 and new_trait.lower() not in ("none", "n/a", "null"):
                if not any(new_trait.lower() == t.lower() for t in traits_list):
                    traits_list.append(new_trait)
                    traits_list = traits_list[-15:]

            updated = update_user_profile(
                profile_id=profile_id,
                humor_and_tone=parsed.get("humor_and_tone") or profile.get("humor_and_tone"),
                bio_summary=parsed.get("bio_summary") or profile.get("bio_summary"),
                response_directive=parsed.get("response_directive") or profile.get("response_directive"),
                learned_traits=traits_list,
                public_summary=(parsed.get("public_summary") or None) if shared_chat else None,
            )
            if updated and on_profile_updated:
                cb_res = on_profile_updated(updated)
                if hasattr(cb_res, "__await__"):
                    await cb_res
        except Exception:
            pass

    async def _public_summary_from_shared(
        self, profile: Dict[str, Any], shared_lines: List[str], main_cfg: Dict[str, Any]
    ) -> Optional[str]:
        """1-2 sentences other household members may read, written from shared-chat messages only (separate
        call, so nothing from locked chats can bleed in). None keeps the current summary."""
        if not shared_lines:
            return None
        res = await runtime_manager.generate_chat(
            slot_name="main",
            slot_cfg=main_cfg,
            messages=[
                {
                    "role": "system",
                    "content": "Write 1-2 friendly sentences that other members of this household may read about this person: "
                    "their interests and vibe only. Nothing personal, private or sensitive. Reply with the sentences only.",
                },
                {"role": "user", "content": f"Name: {profile.get('display_name')}\nTheir messages:\n" + "\n".join(shared_lines[-30:])},
            ],
            keep_alive="15m",
            temperature=0.3,
            silent_bus=True,
        )
        text = (res.get("content") or "").strip().strip('"') if res.get("ok") else ""
        return text[:600] or None

    async def analyze_and_rebuild_profile_from_history(self, profile_id: str) -> Optional[Dict[str, Any]]:
        """
        Deep-scans all historical messages sent by this user/device in SQLite and uses the Main Model
        to synthesize a comprehensive psychological dossier, learned traits list, and custom response strategy.
        """
        profile = get_user_profile(profile_id)
        if not profile:
            return None

        # Strict attribution by profile_id only (fuzzy device-name matching could pull in other people's
        # messages). Temporary chats are never read. Locked chats feed the full dossier (only this person and
        # the Host can see it) but not the public summary, which is built from shared chats alone.
        threads = list_chat_threads(profile_id=profile_id, is_host=True)
        ephemeral_ids = {t["chat_id"] for t in threads if t.get("is_ephemeral")}
        locked_ids = {t["chat_id"] for t in threads if t.get("is_locked")}
        all_msgs = list_messages(limit=240)
        user_lines: List[str] = []
        shared_lines: List[str] = []

        for m in reversed(all_msgs):  # newest first so the sample reflects recent behaviour
            if m.get("role") != "user" or m.get("chat_id") in ephemeral_ids:
                continue
            meta = m.get("metadata") or {}
            msg_prof_id = meta.get("profile_id", "")
            legacy_host_msg = profile_id == "usr-host" and not msg_prof_id
            if msg_prof_id == profile_id or legacy_host_msg:
                user_lines.append(f"- {m.get('content', '')}")
                if m.get("chat_id") not in locked_ids:
                    shared_lines.append(f"- {m.get('content', '')}")
            if len(user_lines) >= 120:
                break
        user_lines.reverse()
        shared_lines.reverse()

        if not user_lines:
            return profile

        sample_block = "\n".join(user_lines[-30:])
        settings = get_settings()
        main_cfg = settings["models"]["main"]

        sys_prompt = (
            "You are PixelBro's Master Behavioral Profiler. Examine the historical messages sent by this user "
            "and return ONLY a JSON object with:\n"
            "{\n"
            '  "humor_and_tone": "Concise description of their communication style, humor, sarcasm, and vibe",\n'
            '  "bio_summary": "2-3 sentence psychological & interest dossier summarizing their personality, running jokes, and how they use PixelBro.",\n'
            '  "response_directive": "Actionable instructions for how PixelBro should respond to them (tone, wit, handling of jokes vs serious requests)",\n'
            '  "learned_traits": ["Trait/fact 1", "Trait/fact 2", "Trait/fact 3", "Trait/fact 4", "Trait/fact 5"]\n'
            "}"
        )

        res = await runtime_manager.generate_chat(
            slot_name="main",
            slot_cfg=main_cfg,
            messages=[
                {"role": "system", "content": sys_prompt},
                {
                    "role": "user",
                    "content": (
                        f"User Profile: {profile.get('display_name')} (Honorific: {profile.get('honorific')}, Role: {profile.get('role_relation')})\n"
                        f"Messages sent by this user ({len(user_lines)} total):\n{sample_block}\n\n"
                        f"Synthesize updated JSON profile:"
                    ),
                },
            ],
            keep_alive="15m",
            temperature=0.25,
        )

        if res.get("ok") and res.get("content"):
            json_match = re.search(r"\{[\s\S]*\}", res["content"])
            if json_match:
                try:
                    parsed = json.loads(json_match.group(0))
                    traits = parsed.get("learned_traits")
                    if not isinstance(traits, list) or not traits:
                        traits = profile.get("learned_traits") or []
                    return update_user_profile(
                        profile_id=profile_id,
                        humor_and_tone=parsed.get("humor_and_tone") or profile.get("humor_and_tone"),
                        bio_summary=parsed.get("bio_summary") or profile.get("bio_summary"),
                        response_directive=parsed.get("response_directive") or profile.get("response_directive"),
                        learned_traits=[str(t) for t in traits[:12]],
                        public_summary=await self._public_summary_from_shared(profile, shared_lines, main_cfg),
                    )
                except Exception:
                    pass
        return profile

    def _build_life_context_prompt(
        self,
        settings: Dict[str, Any],
        active_profile: Optional[Dict[str, Any]] = None,
        source_device_label: str = "Host MacBook Pro",
        is_ephemeral: bool = False,
    ) -> str:
        tasks = [t for t in list_tasks() if not t.get("completed")][:8]
        memories = list_memories()[:8]
        all_profiles = list_user_profiles()

        tasks_str = "\n".join(
            [f"- [{t['priority'].upper()}] {t['title']} (Category: {t['category']}, Due: {t['due_date']})" for t in tasks]
        ) or "No pending tasks."

        mem_str = "\n".join([f"- ({m['tag']}) {m['content']}" for m in memories]) or "No stored memories."

        prof = active_profile or get_user_profile("usr-host") or {
            "display_name": settings.get("user_name", "Sir"),
            "honorific": settings.get("user_name", "Sir"),
            "role_relation": "Primary Creator",
            "humor_and_tone": "Witty, sharp, executive",
            "bio_summary": "Primary operator of PixelBro.",
            "response_directive": "Address as 'Sir' and respond with crisp British wit.",
            "learned_traits": [],
        }

        traits_bullets = "\n".join([f"  * {t}" for t in (prof.get("learned_traits") or [])]) or "  * Observing user traits..."
        other_users_lines = []
        for op in all_profiles:
            if op.get("profile_id") != prof.get("profile_id"):
                devs_str = ", ".join(op.get("linked_devices") or []) or "Remote"
                other_users_lines.append(
                    f"- {op.get('display_name')} (Addressed as '{op.get('honorific')}', Device: {devs_str}): {op.get('humor_and_tone')}"
                )
        other_users_block = "\n".join(other_users_lines) or "None."

        ephemeral_notice = ""
        if is_ephemeral:
            ephemeral_notice = (
                "\n\n=== [CRITICAL SECURITY & PRIVACY DIRECTIVE: PRIVATE INCOGNITO CHANNEL] ===\n"
                "- This channel is strictly PRIVATE, INCOGNITO, and VOLATILE. Messages exist ONLY in RAM.\n"
                "- PERSISTENT MEMORY STORAGE IS DISABLED: Do NOT record memories, facts, preferences, or tasks to persistent storage.\n"
                "- DO NOT emit <ADD_TASK>, <REMOVE_TASK>, <COMPLETE_TASK>, or <ADD_MEMORY> tags.\n"
                "- When the server restarts or session ends, this entire conversation is permanently purged.\n"
                "============================================================================\n"
            )

        learned_guide = get_learned_preferences().get("guide", "")
        learned_block = (
            "\n=== LEARNED RESPONSE PREFERENCES (distilled from users' ratings of your past replies; follow them) ===\n"
            f"{learned_guide}\n"
            if learned_guide
            else ""
        )

        return (
            f"{settings.get('system_persona', '')}\n{learned_block}{ephemeral_notice}\n"
            f"=== ACTIVE SPEAKER PROFILE (RESPOND APPROPRIATELY TO THIS USER!) ===\n"
            f"- Speaking Now: {prof.get('display_name')} (via {source_device_label})\n"
            f"- Preferred Honorific / Address As: \"{prof.get('honorific', 'Sir')}\"\n"
            f"- Relationship / Role: {prof.get('role_relation', 'Companion')}\n"
            f"- User's Humor & Communication Style: {prof.get('humor_and_tone', '')}\n"
            f"- PixelBro Dossier on This User: {prof.get('bio_summary', '')}\n"
            f"- Learned Traits & Running Gags:\n{traits_bullets}\n"
            f"- HOW TO RESPOND TO THIS USER: {prof.get('response_directive', '')}\n"
            f"- CALIBRATION RULE: You DO understand humor, irony, deadpan exaggeration, and sarcasm! "
            f"When a user makes an obviously absurd, hyperbolic, or running-gag joke (such as 'bathing toaster', 'gremlins', "
            f"'pretending to be a potato in mud', or sci-fi 'cybernetic eye replacement'), DO NOT give a stiff, preachy, or literal safety lecture. "
            f"Instead, match their wit with dry, playful deadpan humor while staying helpful!\n"
            f"====================================================================\n\n"
            f"=== OTHER KNOWN USERS IN MULTI-DEVICE ROOM ===\n"
            f"{other_users_block}\n"
            f"==============================================\n\n"
            f"=== CRITICAL HARDWARE & ORCHESTRATION DIRECTIVE ===\n"
            f"- NEVER roleplay or pretend to unload models or run the Diffusion Specialist in plain text.\n"
            f"- NEVER create or offer images on your own initiative. Stories, summaries, task lists, jokes, and explanations are TEXT ONLY. "
            f"NEVER mention the Diffusion Specialist, Unified Memory swaps, or image synthesis in a normal reply.\n"
            f"- NEVER output fake placeholder image URLs (such as `via.placeholder.com` or `example.com`).\n"
            f"- ONLY when the user's latest message EXPLICITLY asks you to generate, draw, render, or retry an image, "
            f"output ONLY `<HANDOFF_DIFFUSION>detailed visual prompt describing the scene to render</HANDOFF_DIFFUSION>` "
            f"and the PixelBro hardware bus will automatically unload you, run the real SDXL-Turbo GPU model, and attach the real image!\n"
            f"- TASK & TO-DO LIST TOOL TAGS: Whenever you add a task to the To-Do list (either because the user asked you to add a task, "
            f"or because they said 'Yes' to your offer to add a task), include `<ADD_TASK>Exact Task Title</ADD_TASK>` in your response "
            f"(and `<REMOVE_TASK>Exact Task Title</REMOVE_TASK>` when removing a task). The PixelBro backend will execute the tag in SQLite and strip the tag from your visible reply.\n"
            f"===================================================\n\n"
            f"=== USER CONTEXT & DAY-TO-DAY STATE ===\n"
            f"Active To-Do Tasks:\n{tasks_str}\n\n"
            f"Persistent Memory Vault:\n{mem_str}\n"
            f"=======================================\n"
        )

    async def compose_song_via_main_model(
        self,
        user_prompt: str,
        main_cfg: Dict[str, Any],
        recent_messages: List[Dict[str, Any]],
        default_duration: int,
    ) -> Dict[str, Any]:
        """Main Model writes the song: title, ACE-Step style caption, structured lyrics and length."""
        history = "\n".join(
            f"{m.get('role', 'user').upper()}: {(m.get('content') or '')[:200]}" for m in recent_messages[-4:]
        )
        sys_msg = (
            "You are PixelBro's songwriter. Turn the user's request into a song for a music generation model.\n"
            "Reply with ONLY JSON:\n"
            '{"title": "short song title", '
            '"style": "comma-separated tags: genre, sub-genre, mood, key instruments, vocal type (e.g. male vocals), tempo/BPM", '
            '"lyrics": "full lyrics using section tags on their own lines: [verse], [chorus], [bridge], [outro]", '
            f'"duration_sec": number between 30 and 240 (default {default_duration})}}\n'
            "Rules: if the user supplied their own lyrics, keep them verbatim and only add section tags. Write singable, "
            "rhyming lines (4-8 per section). Match the length to roughly 2.5 seconds per lyric line. No commentary."
        )
        res = await runtime_manager.generate_chat(
            "main",
            main_cfg,
            [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": f"Recent conversation:\n{history}\n\nSong request: {user_prompt}"},
            ],
            keep_alive="10m",
            temperature=0.7,
            silent_bus=True,
        )
        song: Dict[str, Any] = {}
        if res.get("ok"):
            match = re.search(r"\{[\s\S]*\}", res.get("content") or "")
            if match:
                try:
                    song = json.loads(match.group(0))
                except ValueError:
                    song = {}
        title = str(song.get("title") or "Untitled").strip()[:80]
        style = str(song.get("style") or "pop, upbeat, catchy, female vocals, 110 BPM").strip()[:600]
        lyrics = str(song.get("lyrics") or "").strip()
        if not lyrics:
            lyrics = f"[verse]\n{user_prompt}\n\n[chorus]\n{user_prompt}"
        try:
            duration = int(float(song.get("duration_sec") or default_duration))
        except (TypeError, ValueError):
            duration = default_duration
        return {"title": title, "style": style, "lyrics": lyrics[:6000], "duration_sec": max(30, min(240, duration))}

    async def compose_video_via_main_model(
        self,
        user_prompt: str,
        main_cfg: Dict[str, Any],
        recent_messages: List[Dict[str, Any]],
        default_duration: int,
    ) -> Dict[str, Any]:
        """Main Model writes the shot: a title, an LTX-style scene prompt (visuals, motion, camera, sound) and length."""
        history = "\n".join(
            f"{m.get('role', 'user').upper()}: {(m.get('content') or '')[:200]}" for m in recent_messages[-4:]
        )
        sys_msg = (
            "You are PixelBro's video director. Turn the user's request into ONE short shot for a text-to-video model "
            "that also generates the soundtrack.\n"
            "Reply with ONLY JSON:\n"
            '{"title": "short clip title", '
            '"prompt": "one flowing paragraph, 60-150 words, present tense: the subject and what it does, the setting, '
            "lighting and colors, camera framing and movement (e.g. slow dolly-in, handheld, static wide), the visual style, "
            'and what we hear (ambient sound, music mood, or a short line of dialogue in quotes)", '
            f'"duration_sec": number between 2 and 10 (default {default_duration})}}\n'
            "Rules: describe a single continuous shot, no scene cuts, no on-screen text. Keep it concrete and visual. No commentary."
        )
        res = await runtime_manager.generate_chat(
            "main",
            main_cfg,
            [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": f"Recent conversation:\n{history}\n\nVideo request: {user_prompt}"},
            ],
            keep_alive="10m",
            temperature=0.6,
            silent_bus=True,
        )
        shot: Dict[str, Any] = {}
        if res.get("ok"):
            match = re.search(r"\{[\s\S]*\}", res.get("content") or "")
            if match:
                try:
                    shot = json.loads(match.group(0))
                except ValueError:
                    shot = {}
        title = str(shot.get("title") or "Untitled clip").strip()[:80]
        prompt = str(shot.get("prompt") or user_prompt).strip()[:1500]
        try:
            duration = int(float(shot.get("duration_sec") or default_duration))
        except (TypeError, ValueError):
            duration = default_duration
        return {"title": title, "prompt": prompt, "duration_sec": max(2, min(10, duration))}

    async def translate_prompt_via_main_model(
        self,
        user_prompt: str,
        target_slot: str,
        main_cfg: Dict[str, Any],
        recent_messages: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Uses the Main Model AND recent conversation context to translate/optimize the user's
        request (including follow-ups like 'Show me that', 'Regenerate it', or 'Fetch me a creative interpretation')
        into a complete, self-contained prompt for the specialist model.
        """
        await runtime_manager.emit_state(
            bus_state="TRANSLATING_PROMPT",
            active_slot="main",
            active_model_id=main_cfg.get("model_id", ""),
            event_msg=f"Main Model ({main_cfg.get('model_id')}) translating prompt for {target_slot.upper()} specialist...",
        )

        recent = recent_messages or []
        history_lines = []
        for m in recent[-6:]:
            r_label = m.get("role", "user").upper()
            c_text = (m.get("content") or "")[:300].replace("\n", " ")
            history_lines.append(f"{r_label}: {c_text}")
        history_context = "\n".join(history_lines)

        if target_slot == "diffusion":
            sys_instruction = (
                "You are PixelBro's Diffusion Prompt Translator. "
                "Using the recent conversation context and the user's latest request, write a vivid, concrete, "
                "self-contained image generation prompt optimized for Stable Diffusion XL (SDXL). "
                "If the user is asking for an abstract concept (like 'the sound of one hand clapping') or saying 'try again' / 'show me', "
                "translate that concept from the conversation history into a rich visual scene with subject details, lighting, "
                "camera composition, atmosphere, and artistic style. "
                "Output ONLY the final visual prompt in 1-2 sentences, with no markdown links and no extra commentary."
            )
        elif target_slot == "coding":
            sys_instruction = (
                "You are PixelBro's Principal Software Architect Router. "
                "Using the conversation context and the user's request, write a clear, structured engineering specification "
                "for a specialized Coding LLM. Specify the language/stack, required features, clean error handling, "
                "and complete runnable code requirements. Output ONLY the translated specification prompt."
            )
        else:
            sys_instruction = (
                "You are PixelBro's Deep Reasoning Router. "
                "Using the conversation context and the user's request, formulate a comprehensive, rigorous "
                "analytical prompt for a chain-of-thought deep reasoning model (such as DeepSeek-R1). "
                "If the user is asking to 'proceed with that task' or referring to a task or topic from recent conversation "
                "(such as 'Review Ethical Frameworks Regarding Aggression'), identify that specific task and instruct the reasoning model "
                "to provide an exhaustive, multi-perspective examination (including deontological, consequentialist, virtue ethics, "
                "and contextual justifications/critiques), systematically addressing core premises, trade-offs, and logical conclusions. "
                "Output ONLY the translated reasoning specification."
            )

        user_input_with_ctx = (
            f"Recent Conversation Context:\n{history_context}\n\n"
            f"Latest User Request: {user_prompt}\n\n"
            f"Translated Specialist Prompt:"
            if history_context
            else user_prompt
        )

        res = await runtime_manager.generate_chat(
            slot_name="main",
            slot_cfg=main_cfg,
            messages=[
                {"role": "system", "content": sys_instruction},
                {"role": "user", "content": user_input_with_ctx},
            ],
            keep_alive="2m",
            temperature=0.35,
        )

        if res.get("ok") and res.get("content", "").strip():
            cleaned_out = res["content"].strip().strip('"').strip("'")
            # Strip any accidental markdown image links if the LLM tried to include one
            cleaned_out = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", cleaned_out).strip()
            return {
                "ok": True,
                "translated_prompt": cleaned_out or user_prompt,
                "translator_model": main_cfg.get("model_id"),
                "used_llm": True,
                "elapsed_sec": res.get("elapsed_sec", 0.0),
            }

        # Fallback structured prompt translation if Main Model is not pulled yet
        if target_slot == "diffusion":
            cleaned = re.sub(
                r"^(please\s+)?((?:pixelbro|jarvis)[,\s]+)?(can you\s+)?(create|generate|draw|make|render|paint|show me)\s+(me\s+)?(an?\s+|the\s+)?(image|picture|photo|artwork|illustration)?\s*(of\s+)?",
                "",
                user_prompt.strip(),
                flags=re.IGNORECASE,
            ).strip()
            translated = (
                f"Cinematic ultra-detailed concept render of {cleaned or user_prompt}, "
                "volumetric lighting, intricate details, sharp focus, 8k octane render, "
                "dramatic composition, photorealistic materials"
            )
        elif target_slot == "coding":
            translated = (
                f"### Engineering Specification (Translated by PixelBro)\n"
                f"**Objective**: {user_prompt}\n"
                f"**Requirements**:\n"
                f"1. Provide complete, production-ready, well-commented code with no placeholders.\n"
                f"2. Include clear architecture structure, error handling, and instructions to run."
            )
        else:
            resolved_subject = user_prompt
            if re.search(r"\b(proceed|execute|do|work\s+on|start|run|carry\s+out)\b.*\btask\b", user_prompt, re.IGNORECASE):
                for m in reversed(recent[-6:]):
                    c = m.get("content") or ""
                    m_task = re.search(r'(?:task\s+added|added|task)\s*[:"]\s*([^"\n\r]{4,120})["\.]?', c, re.IGNORECASE)
                    if m_task:
                        resolved_subject = m_task.group(1).strip()
                        break
            translated = (
                f"Perform a comprehensive, rigorous step-by-step philosophical, ethical, and logical analysis of the following:\n\n"
                f"**Subject**: {resolved_subject}\n\n"
                f"**Analytical Directives**:\n"
                f"1. Deconstruct and compare key frameworks (e.g., deontological, utilitarian, virtue-based, and contextual).\n"
                f"2. Critically examine premises, potential justifications, boundary conditions, and counter-arguments.\n"
                f"3. Provide a synthesized, logically sound conclusion."
            )

        return {
            "ok": True,
            "translated_prompt": translated,
            "translator_model": f"{main_cfg.get('model_id')} (Heuristic Fallback)",
            "used_llm": False,
            "main_error": res.get("error", ""),
            "elapsed_sec": 0.02,
        }

    @staticmethod
    def _strip_diffusion_boilerplate(text: str) -> str:
        """Removes the canned 'I translated your visual request...' paragraph (and variants) the main model may mimic from history."""
        if not text:
            return text
        cleaned = re.sub(
            r"^[^\n]*(?:translated your visual request|Diffusion Specialist[^\n]*Unified Memory|synthesized the image on your M1 Pro)[^\n]*\n*",
            "",
            text.strip(),
            flags=re.IGNORECASE,
        ).strip()
        return cleaned or text

    def _detect_hallucinated_diffusion_in_main_reply(self, reply_text: str) -> Optional[str]:
        """
        Safety-net interceptor:
        If the Main Model ever outputs `<HANDOFF_DIFFUSION>...</HANDOFF_DIFFUSION>` OR tries to
        roleplay "Initiating Image Synthesis" / "Running the Diffusion Specialist" / `via.placeholder.com`,
        extracts the intended visual prompt so PixelBro can immediately run the REAL Diffusion Specialist!
        """
        if not reply_text:
            return None

        # 1. Explicit handoff tag
        tag_match = re.search(r"<HANDOFF_DIFFUSION>([\s\S]+?)</HANDOFF_DIFFUSION>", reply_text, re.IGNORECASE)
        if tag_match:
            return tag_match.group(1).strip()

        # 2. Check if the Main Model tried to roleplay image synthesis or output a fake placeholder image
        lower = reply_text.lower()
        is_fake_synthesis = (
            "via.placeholder.com" in lower
            or "initiating image synthesis" in lower
            or "running the diffusion specialist" in lower
            or "image synthesis complete" in lower
            or bool(re.search(r"!\[[^\]]+\]\(https?://", reply_text))
        )
        if not is_fake_synthesis:
            return None

        # Extract Scene / Visual Description or alt text from the hallucinated reply
        scene_match = re.search(r"\*\*Scene\*\*:\s*([^\n]+)", reply_text, re.IGNORECASE)
        details_match = re.search(r"\*\*Details\*\*:\s*([^\n]+)", reply_text, re.IGNORECASE)
        if scene_match:
            extracted = scene_match.group(1).strip()
            if details_match:
                extracted += ", " + details_match.group(1).strip()
            return extracted

        alt_match = re.search(r"!\[([^\]]+)\]\(", reply_text)
        if alt_match and len(alt_match.group(1).strip()) > 3:
            return f"Artistic, atmospheric high-detail visual illustration of '{alt_match.group(1).strip()}', dramatic lighting, 8k concept art"

        return "Ethereal, atmospheric zen artistic visualization, dramatic volumetric lighting, intricate details, 8k render"

    async def explain_model_failure_via_main_model(
        self,
        failed_slot: str,
        failed_model_id: str,
        raw_error: str,
        fix_hint: str = "",
    ) -> str:
        settings = get_settings()
        main_cfg = settings["models"]["main"]

        if failed_slot != "main":
            prompt = (
                f"As PixelBro, explain to the user clearly and concisely why the '{failed_slot.upper()}' "
                f"specialist model ('{failed_model_id}') failed to load on their 2021 M1 Pro MacBook Pro (32GB RAM).\n"
                f"Captured Error Reason: {raw_error}\n"
                f"Recommended Fix: {fix_hint}\n"
                f"Keep it to 3-4 sentences in your signature helpful PixelBro persona and state the exact fix."
            )
            res = await runtime_manager.generate_chat(
                slot_name="main",
                slot_cfg=main_cfg,
                messages=[
                    {"role": "system", "content": settings.get("system_persona", "")},
                    {"role": "user", "content": prompt},
                ],
                keep_alive="10m",
                temperature=0.3,
            )
            if res.get("ok") and res.get("content", "").strip():
                return res["content"].strip()

        return (
            f"Sir, I intercepted a load failure on the **{failed_slot.upper()}** module (`{failed_model_id}`). "
            f"**Diagnostic Reason:** {raw_error} "
            f"**Recommended Action:** {fix_hint or f'Open the Models tab in Settings and click Pull Model for `{failed_model_id}`, or select an already-installed model.'}"
        )

    async def run_all_models_sanity_check(
        self, slots: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        settings = get_settings()
        target_slots = slots or ["main", "coding", "reasoning", "diffusion"]
        results: List[Dict[str, Any]] = []
        failures: List[Dict[str, Any]] = []

        await runtime_manager.emit_state(
            bus_state="SANITY_CHECK",
            active_slot="all",
            active_model_id="Diagnostic Sweep",
            event_msg="Running PixelBro Sanity Check across all configured model slots...",
        )

        for slot in target_slots:
            slot_cfg = settings["models"].get(slot, {})
            probe = await runtime_manager.probe_model_slot(slot, slot_cfg)
            if not probe["ok"]:
                ai_explanation = await self.explain_model_failure_via_main_model(
                    failed_slot=slot,
                    failed_model_id=probe["model_id"],
                    raw_error=probe["raw_error"],
                    fix_hint=probe.get("fix_hint", ""),
                )
                probe["ai_explanation"] = ai_explanation
                failures.append(probe)
            else:
                probe["ai_explanation"] = (
                    f"{slot.upper()} module (`{probe['model_id']}`) passed sanity verification in {probe['latency_ms']}ms."
                )

            add_sanity_log(
                slot=slot,
                model_id=probe["model_id"],
                status="PASS" if probe["ok"] else "FAIL",
                raw_error=probe.get("raw_error", ""),
                ai_explanation=probe["ai_explanation"],
            )
            results.append(probe)

        if not failures:
            summary_report = (
                "All configured neural modules (**Main**, **Coding**, **Reasoning**, and **Diffusion**) "
                "passed sanity verification and are ready for Unified Memory swapping on your M1 Pro."
            )
        else:
            lines = [
                f"⚠️ **PixelBro Sanity Check Alert** — {len(failures)} of {len(results)} model slot(s) reported load errors:\n"
            ]
            for f in failures:
                lines.append(f"- **{f['slot'].upper()} (`{f['model_id']}`)**: {f['ai_explanation']}")
            summary_report = "\n".join(lines)

        await runtime_manager.emit_state(
            bus_state="IDLE",
            active_slot="none",
            active_model_id="none",
            event_msg=f"Sanity check complete: {len(results) - len(failures)}/{len(results)} models online",
        )

        return {
            "ok": len(failures) == 0,
            "total_checked": len(results),
            "passed": len(results) - len(failures),
            "failed": len(failures),
            "results": results,
            "pixelbro_summary": summary_report,
            "timestamp": time.time(),
        }

    async def process_user_prompt(
        self,
        prompt: str,
        route_override: str = "auto",
        source_device_label: str = "Host MacBook Pro",
        profile_id: str = "usr-host",
        chat_id: str = "chat-main",
        progress_cb: Optional[Callable[[Dict[str, Any]], Any]] = None,
        user_msg_cb: Optional[Callable[[Dict[str, Any]], Any]] = None,
        profile_updated_cb: Optional[Callable[[Dict[str, Any]], Any]] = None,
        stream_cb: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> Dict[str, Any]:
        """
        Full PixelBro Request Pipeline with User Profile Adaptation, Context-Aware Routing,
        and Continuous Behavioral Profile Evolution.
        """
        settings = get_settings()
        models_cfg = settings["models"]
        mem_cfg = settings["memory_management"]

        # Resolve active user profile & apply instant self-identification/preference signals
        raw_profile = get_user_profile(profile_id) or get_user_profile("usr-host") or {
            "profile_id": "usr-host",
            "display_name": settings.get("user_name", "Sir"),
            "honorific": settings.get("user_name", "Sir"),
            "role_relation": "Primary Creator",
            "humor_and_tone": "Witty, sharp, executive",
            "bio_summary": "Primary operator of PixelBro.",
            "response_directive": "Address as 'Sir' and respond with crisp British wit.",
            "learned_traits": [],
        }

        resolved_chat_id = (chat_id or "").strip() or "chat-main"
        thread_info = get_chat_thread(resolved_chat_id)
        is_ephemeral_thread = bool(thread_info and thread_info.get("is_ephemeral"))

        # In Ephemeral / Incognito mode: do NOT update or save to persistent user profile!
        if is_ephemeral_thread:
            signal_res = {"updated": False, "profile": raw_profile, "new_traits": []}
            active_profile = raw_profile
        else:
            signal_res = self._apply_instant_profile_signals(prompt, raw_profile)
            active_profile = signal_res["profile"]
            if signal_res.get("updated") and profile_updated_cb:
                try:
                    cb_r = profile_updated_cb(active_profile)
                    if hasattr(cb_r, "__await__"):
                        await cb_r
                except Exception:
                    pass

        resolved_profile_id = active_profile.get("profile_id", "usr-host")
        ACTING_PROFILE.set(resolved_profile_id)
        resolved_profile_name = active_profile.get("display_name", "User")
        resolved_honorific = active_profile.get("honorific", "Sir")

        # Fetch conversation history for THIS chat thread BEFORE inserting the new user message
        prior_messages = list_messages(limit=12, chat_id=resolved_chat_id)

        # Auto-title a fresh chat thread ("New Chat" / "Private Channel") from its first user message
        if not prior_messages and resolved_chat_id != "chat-main":
            if thread_info and (thread_info.get("title") or "").strip().lower() in (
                "new chat",
                "private channel",
                "locked chat",
                "untitled chat",
                "private (no memory)",
            ):
                auto_title = re.sub(r"\s+", " ", prompt.strip())[:36].strip()
                if len(prompt.strip()) > 36:
                    auto_title += "…"
                if auto_title:
                    update_chat_thread(resolved_chat_id, title=auto_title)

        user_msg = add_message(
            "user",
            prompt,
            {
                "route_override": route_override,
                "source_device": source_device_label,
                "profile_id": resolved_profile_id,
                "profile_name": resolved_profile_name,
                "honorific": resolved_honorific,
                "chat_id": resolved_chat_id,
                "is_ephemeral": is_ephemeral_thread,
            },
            chat_id=resolved_chat_id,
        )
        if user_msg_cb:
            try:
                res_cb = user_msg_cb(user_msg)
                if hasattr(res_cb, "__await__"):
                    await res_cb
            except Exception:
                pass

        if is_ephemeral_thread:
            life_actions = []
        else:
            life_actions = self._extract_life_actions(
                prompt,
                prior_messages=prior_messages,
                category=f"PixelBro ({resolved_profile_name})",
            )
        swap_timeline: List[Dict[str, Any]] = []

        async def record_step(step_name: str, detail: str, status: str = "ok") -> None:
            entry = {
                "step": step_name,
                "detail": detail,
                "status": status,
                "source_device": source_device_label,
                "profile_name": resolved_profile_name,
                "timestamp": round(time.time(), 2),
            }
            swap_timeline.append(entry)
            if progress_cb:
                try:
                    r = progress_cb(entry)
                    if hasattr(r, "__await__"):
                        await r
                except Exception:
                    pass

        # While another device's heavy task has the main model unloaded, ordinary chat goes to the standby model
        standby_mode = runtime_manager.heavy_task_running() and "standby" in models_cfg

        # Determine target slot using 2-stage router (Heuristic + Context-Aware Main Model Classifier)
        if route_override not in ("auto", "", None) and route_override in models_cfg and route_override != "standby":
            target_slot = route_override
        else:
            heuristic_slot = self._classify_intent_heuristic(prompt, recent_messages=prior_messages)
            if heuristic_slot:
                target_slot = heuristic_slot
            else:
                target_slot = await self.classify_intent_with_llm(
                    user_prompt=prompt,
                    recent_messages=prior_messages,
                    main_cfg=models_cfg["standby"] if standby_mode else models_cfg["main"],
                )

        await record_step(
            "INTENT_ROUTER",
            f"[{resolved_profile_name} // {source_device_label}] Routed request to [{target_slot.upper()}] module ({models_cfg[target_slot]['model_id']})",
        )

        # CASE 1: Handled by Main Model (with Mid-Response Handoff Interceptor if Main decides an image is needed!)
        if target_slot == "main":
            main_cfg = models_cfg["main"]
            reply_slot = "main"
            reply_keep_alive = mem_cfg.get("main_keep_alive", "30m")
            if standby_mode:
                fit = await runtime_manager.standby_memory_check(models_cfg["standby"])
                if not fit.get("ok"):
                    await record_step(
                        "STANDBY_NO_MEMORY",
                        f"Standby model needs ~{fit.get('needed_gb')} GB but only {fit.get('available_gb')} GB is free",
                        status="error",
                    )
                    return add_message(
                        "assistant",
                        f"{resolved_honorific}, I'm in the middle of {runtime_manager.heavy_label or 'a heavy task'} and don't have "
                        "enough free memory to answer properly right now. Give me a minute and ask again.",
                        {
                            "handled_by": "standby_busy",
                            "target_slot": "standby",
                            "profile_id": resolved_profile_id,
                            "profile_name": resolved_profile_name,
                            "honorific": resolved_honorific,
                            "standby": True,
                            "heavy_task": runtime_manager.heavy_label,
                            "swap_timeline": swap_timeline,
                        },
                        chat_id=resolved_chat_id,
                    )
                main_cfg = models_cfg["standby"]
                reply_slot = "standby"
                reply_keep_alive = "3m"  # let it go soon after the main model is back
                await record_step(
                    "STANDBY_MODEL",
                    f"Main model is unloaded for {runtime_manager.heavy_label or 'a heavy task'}; answering with standby model ({main_cfg['model_id']})",
                )
            sys_prompt = self._build_life_context_prompt(
                settings,
                active_profile=active_profile,
                source_device_label=source_device_label,
                is_ephemeral=is_ephemeral_thread,
            )
            chat_msgs = [{"role": "system", "content": sys_prompt}]
            for h in prior_messages[-8:]:
                if h["role"] in ("user", "assistant"):
                    # Filter out any previous hallucinated placeholder markdown from history so the LLM doesn't imitate it!
                    if (h.get("metadata") or {}).get("target_slot") == "diffusion":
                        clean_hist = self._describe_image_for_history(h.get("metadata") or {})
                    elif (h.get("metadata") or {}).get("target_slot") == "music":
                        song = get_track_summary((h.get("metadata") or {}).get("audio_url", ""))
                        clean_hist = f"[PixelBro generated a song here: {song or 'a song'}.]"
                    elif (h.get("metadata") or {}).get("target_slot") == "video":
                        clip = get_video_summary((h.get("metadata") or {}).get("video_url", ""))
                        clean_hist = f"[PixelBro generated a video here: {clip or 'a video clip'}.]"
                    else:
                        clean_hist = self._strip_diffusion_boilerplate(h["content"])
                    clean_hist = re.sub(r"!\[[^\]]*\]\(https?://via\.placeholder\.com[^)]*\)", "[Image Rendered]", clean_hist)
                    if h["role"] == "user":
                        h_meta = h.get("metadata") or {}
                        h_speaker = h_meta.get("profile_name") or h_meta.get("source_device") or "User"
                        chat_msgs.append({"role": "user", "content": f"[Speaker: {h_speaker}]: {clean_hist}"})
                    else:
                        chat_msgs.append({"role": "assistant", "content": clean_hist})
            chat_msgs.append(
                {
                    "role": "user",
                    "content": f"[Speaker: {resolved_profile_name} (Addressed as '{resolved_honorific}')]: {prompt}",
                }
            )

            stream_state = {"emitted": 0}

            async def emit_stream(kind: str, text: str = "") -> None:
                if not stream_cb:
                    return
                try:
                    r_cb = stream_cb({"kind": kind, "text": text})
                    if hasattr(r_cb, "__await__"):
                        await r_cb
                except Exception:
                    pass

            async def on_main_delta(_chunk: str, full: str) -> None:
                # Never stream tool/handoff tags (<ADD_TASK>, <HANDOFF_DIFFUSION>, ...): show text before them only
                visible = full
                tag = re.search(r"<[A-Z/]", full)
                if tag:
                    visible = full[: tag.start()]
                elif full.endswith("<"):
                    visible = full[:-1]
                new_text = visible[stream_state["emitted"]:]
                if new_text:
                    stream_state["emitted"] = len(visible)
                    await emit_stream("delta", new_text)

            standby_job = (
                job_tracker.start("standby", resolved_chat_id, resolved_profile_id, resolved_profile_name)
                if reply_slot == "standby"
                else None
            )
            if standby_job:
                job_tracker.update(standby_job, stage=f"Answering {resolved_profile_name} with the standby model")
            try:
                res = await runtime_manager.generate_chat(
                    slot_name=reply_slot,
                    slot_cfg=main_cfg,
                    messages=chat_msgs,
                    keep_alive=reply_keep_alive,
                    temperature=0.6,
                    on_delta=on_main_delta if stream_cb else None,
                )
            finally:
                if standby_job:
                    job_tracker.finish(standby_job, ok=True)
            if stream_cb and (not res.get("ok") or stream_state["emitted"] == 0):
                await emit_stream("abort")

            if not res.get("ok"):
                explanation = await self.explain_model_failure_via_main_model(
                    failed_slot="main",
                    failed_model_id=main_cfg["model_id"],
                    raw_error=res.get("error", "Unknown error"),
                )
                life_note = ""
                if life_actions:
                    life_note = "\n\n✅ **Life Management Action Saved Locally:** " + ", ".join(
                        [f"{a['type']} ('{a['item'].get('title') or a['item'].get('content')}')" for a in life_actions]
                    )
                final_text = f"⚠️ **Main Model Load Diagnostic**\n\n{explanation}{life_note}"
                await record_step("MAIN_LOAD_ERROR", res.get("error", ""), status="error")
                return add_message(
                    "assistant",
                    final_text,
                    {
                        "handled_by": "diagnostic_fallback",
                        "target_slot": "main",
                        "model_id": main_cfg["model_id"],
                        "profile_id": resolved_profile_id,
                        "profile_name": resolved_profile_name,
                        "error": res.get("error"),
                        "life_actions": life_actions,
                        "swap_timeline": swap_timeline,
                    },
                    chat_id=resolved_chat_id,
                )

            # Check if the Main Model triggered a mid-response Diffusion Handoff (or tried to roleplay image synthesis!)
            res["content"] = self._strip_diffusion_boilerplate(res["content"])
            intercepted_visual_prompt = self._detect_hallucinated_diffusion_in_main_reply(res["content"])
            user_wants_image = route_override == "diffusion" or (
                self._classify_intent_heuristic(prompt, recent_messages=prior_messages) == "diffusion"
            )
            if intercepted_visual_prompt and not user_wants_image:
                # Main model got trigger-happy: drop the handoff and keep only its textual answer
                res["content"] = re.sub(
                    r"<HANDOFF_DIFFUSION>[\s\S]*?</HANDOFF_DIFFUSION>", "", res["content"], flags=re.IGNORECASE
                ).strip() or "Understood."
                intercepted_visual_prompt = None
            if intercepted_visual_prompt:
                await emit_stream("abort")
                target_slot = "diffusion"
                await record_step(
                    "AUTO_DIFFUSION_INTERCEPT",
                    f"Main Model requested visual synthesis — redirecting to real DIFFUSION GPU pipeline ({models_cfg['diffusion']['model_id']})",
                )
            else:
                if is_ephemeral_thread:
                    # In Ephemeral / Incognito mode: strip tool tags, do NOT record tasks/memories to SQLite
                    cleaned_main_reply = re.sub(r"<ADD_TASK[^>]*>[\s\S]+?</ADD_TASK>", "", res["content"], flags=re.IGNORECASE).strip()
                    cleaned_main_reply = re.sub(r"<REMOVE_TASK>[\s\S]+?</REMOVE_TASK>", "", cleaned_main_reply, flags=re.IGNORECASE).strip()
                    cleaned_main_reply = re.sub(r"<COMPLETE_TASK>[\s\S]+?</COMPLETE_TASK>", "", cleaned_main_reply, flags=re.IGNORECASE).strip()
                    cleaned_main_reply = re.sub(r"<ADD_MEMORY>[\s\S]+?</ADD_MEMORY>", "", cleaned_main_reply, flags=re.IGNORECASE).strip()
                    life_actions = []
                else:
                    cleaned_main_reply, life_actions = self._sync_life_actions_from_assistant_reply(
                        res["content"],
                        life_actions,
                        category=f"PixelBro ({resolved_profile_name})",
                    )
                for act in life_actions:
                    item_title = (act.get("item") or {}).get("title") or (act.get("item") or {}).get("content") or ""
                    await record_step(
                        "LIFE_OS_TASK_SYNC",
                        f"Executed {act.get('type', 'action').upper()}: \"{item_title}\"",
                    )
                await record_step(
                    "MAIN_EXECUTION_COMPLETE",
                    f"Main Model ({main_cfg['model_id']}) responded to {resolved_profile_name} at {res.get('tokens_per_sec', 0)} tok/s ({res.get('elapsed_sec')}s)",
                )
                await runtime_manager.emit_state(
                    bus_state="MAIN_READY",
                    active_slot="main",
                    active_model_id=main_cfg["model_id"],
                    event_msg=f"Main Model ({main_cfg['model_id']}) standing by in Unified Memory",
                )
                # Evolve this user's profile asynchronously in the background (only if NOT an ephemeral thread!)
                if not is_ephemeral_thread:
                    asyncio.create_task(
                        self.evolve_user_profile_background(
                            profile_id=resolved_profile_id,
                            user_prompt=prompt,
                            assistant_reply=cleaned_main_reply,
                            main_cfg=main_cfg,
                            on_profile_updated=profile_updated_cb,
                            chat_id=resolved_chat_id,
                        )
                    )
                return add_message(
                    "assistant",
                    cleaned_main_reply,
                    {
                        "handled_by": reply_slot,
                        "target_slot": reply_slot,
                        "model_id": main_cfg["model_id"],
                        "standby": reply_slot == "standby",
                        "heavy_task": runtime_manager.heavy_label if reply_slot == "standby" else "",
                        "profile_id": resolved_profile_id,
                        "profile_name": resolved_profile_name,
                        "honorific": resolved_honorific,
                        "learned_traits_added": signal_res.get("new_traits", []),
                        "tokens_per_sec": res.get("tokens_per_sec", 0),
                        "elapsed_sec": res.get("elapsed_sec", 0),
                        "life_actions": life_actions,
                        "swap_timeline": swap_timeline,
                    },
                    chat_id=resolved_chat_id,
                )
        else:
            intercepted_visual_prompt = None

        # CASE 2: Delegated to a Specialist (Coding, Reasoning, Diffusion or Music). Runs as one queued heavy
        # task, so two songs/images never fight over memory.
        job_box: Dict[str, Optional[str]] = {"id": None}

        async def _specialist_flow() -> Dict[str, Any]:
            # CASE 2: Delegated to Specialist Model (Coding, Diffusion, or Reasoning)
            main_cfg = models_cfg["main"]
            spec_cfg = models_cfg[target_slot]

            # Step A: Translate prompt via Main Model (with full multi-turn conversation context!)
            song: Dict[str, Any] = {}
            shot: Dict[str, Any] = {}
            if target_slot == "video":
                shot = await self.compose_video_via_main_model(
                    user_prompt=prompt,
                    main_cfg=main_cfg,
                    recent_messages=prior_messages,
                    default_duration=int(spec_cfg.get("duration_sec", 4)),
                )
                translated_prompt = shot["prompt"]
                job_tracker.update(
                    job_box["id"], title=shot["title"],
                    units=video_units(shot["duration_sec"], spec_cfg.get("resolution", "704x448")),
                )
            elif target_slot == "music":
                song = await self.compose_song_via_main_model(
                    user_prompt=prompt,
                    main_cfg=main_cfg,
                    recent_messages=prior_messages,
                    default_duration=int(spec_cfg.get("duration_sec", 90)),
                )
                translated_prompt = f"{song['title']} — {song['style']}"
                job_tracker.update(job_box["id"], title=song["title"], units=song["duration_sec"] / 60)
            elif intercepted_visual_prompt:
                translated_prompt = intercepted_visual_prompt
            else:
                trans = await self.translate_prompt_via_main_model(
                    user_prompt=prompt,
                    target_slot=target_slot,
                    main_cfg=main_cfg,
                    recent_messages=prior_messages,
                )
                translated_prompt = trans["translated_prompt"]

            await record_step(
                "PROMPT_TRANSLATED",
                f"Main Model translated prompt for {target_slot.upper()}: \"{translated_prompt[:120]}...\"",
            )

            # Steps B-D are the heavy window: the main model is out of memory, so other devices are answered
            # by the standby model until it's reloaded.
            runtime_manager.begin_heavy(_HEAVY_LABELS.get(target_slot, "a heavy task"))
            try:
                # Step B: Unload Main Model from M1 Pro Unified Memory to free RAM for Specialist
                if mem_cfg.get("unload_main_on_handoff", True):
                    unload_res = await runtime_manager.unload_model("main", main_cfg)
                    await record_step(
                        "UNLOAD_MAIN_MODEL",
                        f"Unloaded Main Model ({main_cfg['model_id']}) from Unified Memory ({unload_res.get('elapsed_sec', 0)}s)",
                    )

                job_tracker.update(job_box["id"], stage={
                    "video": "Rendering the video", "music": "Composing the song", "diffusion": "Drawing the image",
                    "reasoning": "Thinking it through", "coding": "Writing the code",
                }.get(target_slot, "Working"))
                # Step C: Load & Execute Specialist Model
                await record_step(
                    f"HANDOFF_TO_{target_slot.upper()}",
                    f"Loading Specialist ({spec_cfg['model_id']}) into Unified Memory...",
                )

                if target_slot == "video":
                    spec_res = await runtime_manager.generate_video(
                        slot_cfg=spec_cfg,
                        prompt=shot["prompt"],
                        duration_sec=shot["duration_sec"],
                    )
                elif target_slot == "music":
                    spec_res = await runtime_manager.generate_music(
                        slot_cfg=spec_cfg,
                        caption=song["style"],
                        lyrics=song["lyrics"],
                        duration_sec=song["duration_sec"],
                    )
                elif target_slot == "diffusion":
                    spec_res = await runtime_manager.generate_image(
                        slot_cfg=spec_cfg,
                        prompt=translated_prompt,
                        negative_prompt="blurry, low quality, distorted, watermark, deformed, text, letters",
                    )
                else:
                    spec_sys = (
                        "You are PixelBro's dedicated Coding Specialist co-processor. Produce clean, complete, "
                        "high-performance code and technical explanations."
                        if target_slot == "coding"
                        else "You are PixelBro's dedicated Deep Reasoning co-processor. Think step-by-step and verify all logic."
                    )
                    spec_res = await runtime_manager.generate_chat(
                        slot_name=target_slot,
                        slot_cfg=spec_cfg,
                        messages=[
                            {"role": "system", "content": spec_sys},
                            {"role": "user", "content": translated_prompt},
                        ],
                        keep_alive=0,
                        temperature=0.2,
                    )

                # Step D: Ensure Specialist is unloaded, then Reload Main Model back into Unified Memory
                if target_slot not in ("diffusion", "music", "video") and spec_cfg.get("provider") == "llama_cpp":
                    await runtime_manager.unload_model(target_slot, spec_cfg)

                await record_step(
                    "UNLOAD_SPECIALIST",
                    f"Released {target_slot.upper()} Specialist ({spec_cfg['model_id']}) from Unified Memory",
                )

                if mem_cfg.get("reload_main_after_handoff", True):
                    job_tracker.update(job_box["id"], stage="Finishing up")
                    reload_res = await runtime_manager.preload_model("main", main_cfg)
                    await record_step(
                        "RELOAD_MAIN_MODEL",
                        f"Reloaded Main Model ({main_cfg['model_id']}) back into Unified Memory ({reload_res.get('elapsed_sec', 0)}s)",
                    )
            finally:
                runtime_manager.end_heavy()

            # Step E: Check if the Specialist failed to load/execute; if so, Main Model explains what happened!
            if not spec_res.get("ok"):
                raw_err = spec_res.get("error", "Unknown specialist error")
                await record_step(f"{target_slot.upper()}_FAILED", raw_err, status="error")
                explanation = await self.explain_model_failure_via_main_model(
                    failed_slot=target_slot,
                    failed_model_id=spec_cfg["model_id"],
                    raw_error=raw_err,
                )
                add_sanity_log(
                    slot=target_slot,
                    model_id=spec_cfg["model_id"],
                    status="FAIL",
                    raw_error=raw_err,
                    ai_explanation=explanation,
                )
                err_msg = (
                    f"🚨 **Specialist Handoff Failure ({target_slot.upper()}: `{spec_cfg['model_id']}`)**\n\n"
                    f"{explanation}\n\n"
                    f"**Translated Prompt Prepared by Main Model:**\n> {translated_prompt}"
                )
                return add_message(
                    "assistant",
                    err_msg,
                    {
                        "handled_by": "main_error_reporter",
                        "target_slot": target_slot,
                        "model_id": spec_cfg["model_id"],
                        "translated_prompt": translated_prompt,
                        "error": raw_err,
                        "swap_timeline": swap_timeline,
                    },
                    chat_id=resolved_chat_id,
                )

            # Specialist succeeded! Format response personalized to active user profile
            if target_slot == "video":
                register_video(
                    spec_res.get("filename", ""),
                    chat_id=resolved_chat_id,
                    profile_id=resolved_profile_id,
                    title=shot["title"],
                    prompt=shot["prompt"],
                    duration_sec=shot["duration_sec"],
                    model_id=spec_cfg["model_id"],
                    is_ephemeral=is_ephemeral_thread,
                )
                content = (
                    f"{resolved_honorific}, here's **{shot['title']}**: a {shot['duration_sec']}s clip with sound, "
                    f"rendered on your M1 Pro in {spec_res.get('elapsed_sec')}s."
                )
                meta = {
                    "handled_by": "video",
                    "target_slot": "video",
                    "model_id": spec_cfg["model_id"],
                    "profile_id": resolved_profile_id,
                    "profile_name": resolved_profile_name,
                    "honorific": resolved_honorific,
                    "video_url": spec_res.get("video_url", ""),
                    "poster_url": spec_res.get("poster_url", ""),
                    "video_title": shot["title"],
                    "video_prompt": shot["prompt"],
                    "video_duration": shot["duration_sec"],
                    "elapsed_sec": spec_res.get("elapsed_sec", 0),
                    "swap_timeline": swap_timeline,
                }
            elif target_slot == "music":
                register_track(
                    spec_res.get("filename", ""),
                    chat_id=resolved_chat_id,
                    profile_id=resolved_profile_id,
                    title=song["title"],
                    caption=song["style"],
                    lyrics=song["lyrics"],
                    duration_sec=song["duration_sec"],
                    model_id=spec_cfg["model_id"],
                    is_ephemeral=is_ephemeral_thread,
                )
                content = (
                    f"{resolved_honorific}, I wrote and produced **{song['title']}** for you "
                    f"({song['duration_sec']}s, composed in {spec_res.get('elapsed_sec')}s)."
                )
                meta = {
                    "handled_by": "music",
                    "target_slot": "music",
                    "model_id": spec_cfg["model_id"],
                    "profile_id": resolved_profile_id,
                    "profile_name": resolved_profile_name,
                    "honorific": resolved_honorific,
                    "audio_url": spec_res.get("audio_url", ""),
                    "song_title": song["title"],
                    "song_style": song["style"],
                    "song_lyrics": song["lyrics"],
                    "song_duration": song["duration_sec"],
                    "elapsed_sec": spec_res.get("elapsed_sec", 0),
                    "swap_timeline": swap_timeline,
                }
            elif target_slot == "diffusion":
                img_url = spec_res.get("image_url", "")
                content = (
                    f"{resolved_honorific}, I translated your visual request for the **Diffusion Specialist (`{spec_cfg['model_id']}`)**, "
                    f"temporarily unloaded the Main Model from Unified Memory, synthesized the image on your M1 Pro GPU in **{spec_res.get('elapsed_sec')}s**, "
                    f"and reloaded the Main Model back into memory."
                )
                if img_url:
                    register_image(
                        img_url,
                        chat_id=resolved_chat_id,
                        profile_id=resolved_profile_id,
                        prompt=translated_prompt,
                        model_id=spec_cfg["model_id"],
                        is_ephemeral=is_ephemeral_thread,
                    )
                    if not is_ephemeral_thread:
                        image_id = img_url.rsplit("/", 1)[-1]
                        asyncio.create_task(self.analyze_gallery_image(image_id, silent_bus=True))
                meta = {
                    "handled_by": "diffusion",
                    "target_slot": "diffusion",
                    "model_id": spec_cfg["model_id"],
                    "profile_id": resolved_profile_id,
                    "profile_name": resolved_profile_name,
                    "honorific": resolved_honorific,
                    "translated_prompt": translated_prompt,
                    "image_url": img_url,
                    "elapsed_sec": spec_res.get("elapsed_sec", 0),
                    "swap_timeline": swap_timeline,
                }
            else:
                content = spec_res.get("content", "")
                meta = {
                    "handled_by": target_slot,
                    "target_slot": target_slot,
                    "model_id": spec_cfg["model_id"],
                    "profile_id": resolved_profile_id,
                    "profile_name": resolved_profile_name,
                    "honorific": resolved_honorific,
                    "translated_prompt": translated_prompt,
                    "tokens_per_sec": spec_res.get("tokens_per_sec", 0),
                    "elapsed_sec": spec_res.get("elapsed_sec", 0),
                    "swap_timeline": swap_timeline,
                }

            await record_step(
                "HANDOFF_COMPLETE",
                f"{target_slot.upper()} Specialist completed task for {resolved_profile_name} in {spec_res.get('elapsed_sec', 0)}s; Main Model back online.",
            )

            # Evolve this user's profile asynchronously in the background after specialist completion!
            if not is_ephemeral_thread:
                asyncio.create_task(
                    self.evolve_user_profile_background(
                        profile_id=resolved_profile_id,
                        user_prompt=prompt,
                        assistant_reply=content,
                        main_cfg=main_cfg,
                        on_profile_updated=profile_updated_cb,
                        chat_id=resolved_chat_id,
                    )
                )

            return add_message("assistant", content, meta, chat_id=resolved_chat_id)

        queued = runtime_manager.heavy_lock.locked()
        job_box["id"] = job_tracker.start(target_slot, resolved_chat_id, resolved_profile_id, resolved_profile_name, queued=queued)
        if queued:
            await record_step(
                "QUEUED_BEHIND_HEAVY_TASK",
                f"PixelBro is busy with {runtime_manager.heavy_label or 'another heavy task'}; this request will start when it finishes.",
            )
        ok = False
        try:
            async with runtime_manager.heavy_lock:
                job_tracker.update(job_box["id"], working=True, stage="Writing the prompt")
                result = await _specialist_flow()
            ok = not (result.get("metadata") or {}).get("error")
            return result
        finally:
            job_tracker.finish(job_box["id"], ok=ok)

    async def generate_daily_briefing(self) -> Dict[str, Any]:
        settings = get_settings()
        tasks = [t for t in list_tasks() if not t.get("completed")]
        memories = list_memories()
        telemetry = await runtime_manager.get_telemetry()

        high_tasks = [t for t in tasks if t["priority"] == "high"]
        main_cfg = settings["models"]["main"]

        briefing_prompt = (
            f"Generate a crisp, executive PixelBro Daily Briefing for {settings.get('user_name', 'Sir')}.\n"
            f"- Hardware Status: Apple M1 Pro, {telemetry['unified_memory']['available_gb']}GB free of "
            f"{telemetry['unified_memory']['total_gb']}GB Unified Memory.\n"
            f"- Pending Tasks ({len(tasks)} total, {len(high_tasks)} high priority): "
            f"{[t['title'] for t in tasks[:6]]}\n"
            f"- Stored Context Notes: {[m['content'] for m in memories[:4]]}\n"
            f"Keep it structured, motivating, and under 160 words."
        )

        res = await runtime_manager.generate_chat(
            slot_name="main",
            slot_cfg=main_cfg,
            messages=[
                {"role": "system", "content": settings.get("system_persona", "")},
                {"role": "user", "content": briefing_prompt},
            ],
            keep_alive="15m",
            temperature=0.5,
        )

        if res.get("ok") and res.get("content", "").strip():
            text = res["content"].strip()
        else:
            task_bullets = "\n".join([f"• **[{t['priority'].upper()}]** {t['title']} *(Due: {t['due_date']})*" for t in tasks[:5]])
            text = (
                f"Good evening, {settings.get('user_name', 'Sir')}. All PixelBro orchestration buses are online.\n\n"
                f"**M1 Pro Unified Memory Status:** `{telemetry['unified_memory']['used_gb']} GB` used / "
                f"`{telemetry['unified_memory']['available_gb']} GB` available (of `32.0 GB`).\n\n"
                f"**Active Priority Objectives ({len(tasks)} pending):**\n{task_bullets or '• All tasks complete.'}"
            )

        return {
            "ok": True,
            "briefing": text,
            "pending_tasks_count": len(tasks),
            "high_priority_count": len(high_tasks),
            "telemetry": telemetry,
        }


orchestrator = PixelBroOrchestrator()
