# Prompt templates for a 2D reference picture

The generator reads one picture. Anything in it that is not the object, such
as a shadow, a glow or a caption, can end up in the mesh or the texture. Every
prompt therefore asks for the same clean setup.

- **Background:** solid flat white (`#FFFFFF`), no border, vignette or horizon line.
- **Shadows and effects:** no floor or drop shadow, no dark pool under the
  feet, no sparkles, particle trails or rim glow.
- **Framing:** one isolated subject, centred, with at least 10% empty white
  margin on every edge. No cropped hair, hats, horns, tails, hooves or shoes.
- **Lighting:** soft, even, flat studio light. Hard shadows bake into the colour map.
- **Annotations:** no text, turnarounds, colour swatches, inset boxes or
  borders, unless you are deliberately making a multi-view set.

Replace the words in square brackets. Set `[ART_STYLE]` once per project, so
that every asset matches.

## 1. Humanoid characters (symmetrical A-pose)

Portrait picture, 768x1024.

```text
High-resolution front-facing full-body 3D game character reference sheet of a single [CHARACTER] in a clean symmetrical A-pose, standing straight with legs slightly parted and arms angled smoothly outward about 35 degrees from the torso, relaxed open palms facing slightly inward, head to toe including footwear completely visible with generous margin. [ART_STYLE] proportions, clear facial anatomy, [HAIR_STYLE_AND_COLOR], wearing [OUTFIT_DESCRIPTION] with crisp layered seams (hemline above mid-shin so lower legs and footwear remain clearly separated for rigging). Soft even front studio softbox lighting, crisp clean edges, isolated on a pure solid #FFFFFF white background, zero floor shadows, zero glowing particles, no wings, no handheld props, no text.
```

> [!IMPORTANT]
> Keep wings, capes that hide the arms, and handheld tools off the character
> sheet. Generate them as separate props and attach them in the engine.
> Otherwise they fuse into the hair, back or hands.

## 2. Quadrupeds and mounts (standing on four legs)

```text
High-resolution 3/4-front full-body character render of a single [CREATURE_SPECIES] standing upright in a balanced neutral four-legged pose, all four legs and [HOOVES_OR_PAWS] cleanly separated from each other, full head-to-tail and foot-to-[HORN_OR_EARS] completely visible with generous white margins. [ART_STYLE] game aesthetic, sculpted smooth coat surface, expressive eyes, [MANE_TAIL_OR_MARKINGS]. Soft even studio lighting, crisp silhouette, isolated on a pure solid #FFFFFF white background, zero floor shadow, zero grass or terrain pedestal, zero glowing particles, no text or watermarks.
```

## 3. Props, accessories and scenery

```text
Single centered isolated 3/4-view 3D studio product render of [OBJECT_DESCRIPTION], [ART_STYLE] game aesthetic. Crisp geometric silhouettes, clear material separation between [MATERIAL_1], [MATERIAL_2] and [MATERIAL_3]. Full object framing with generous white margin on all sides (no cropped tips). Soft even studio softbox lighting, isolated on a pure solid #FFFFFF white background, zero cast shadow, zero background scenery, zero floating sparkles or glowing dust particles, zero text.
```

## Check the picture before anyone reviews it

Open the image file and look. Do not judge it from the prompt.

1. The background is pure white, with no grey gradient or oval shadow.
2. Nothing is cropped on any edge.
3. A humanoid has a clear gap between arms and torso, separated legs, visible
   footwear, and no wings or handheld props.
4. A quadruped stands with all four legs separated, with no ground disc.
5. There are no floating particles, bloom flares or captions.
