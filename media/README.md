Put the before/after GIFs for the main README here:

- `footage.gif`: the original clip
- `sfm_render.gif`: the SFM render driven by the tracked camera
- `composite.gif`: the final composite

Keep each under about 5 MB so GitHub shows them inline, for example:

    ffmpeg -i in.mp4 -vf "fps=15,scale=480:-1:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse" out.gif
