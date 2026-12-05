from PIL import Image, ImageDraw
import math
import random

# Create base gradient (slate grey to ochre)
base = Image.new('RGB', (768, 768))
draw_base = ImageDraw.Draw(base)
for y in range(768):
    r_val = int(112 + (205 - 112) * y / 768.0)
    g_val = int(128 + (133 - 128) * y / 768.0)
    b_val = int(144 + (63 - 144) * y / 768.0)
    draw_base.line((0, y, 768, y), fill=(r_val, g_val, b_val))

# Create main image with alpha
img = Image.new('RGBA', (768, 768))
img.paste(base, (0, 0))

def generate_polygon(cx, cy, radius, num_points):
    points = []
    for i in range(num_points):
        angle = 2 * math.pi * i / num_points + random.uniform(-math.pi/12, math.pi/12)
        r = radius * (0.9 + random.random() * 0.2)
        x = cx + r * math.cos(angle)
        y = cy + r * math.sin(angle)
        points.append((x, y))
    return points

# Draw layered glyph forms
for _ in range(5):
    temp = Image.new('RGBA', (768, 768), (0, 0, 0, 0))
    draw_temp = ImageDraw.Draw(temp)
    
    # Choose color with occasional turquoise burst
    if random.random() < 0.1:
        fill_color = (100, 200, 200, 192)  # Pale turquoise, 75% opacity
    else:
        earth_colors = [(205, 133, 63, 128), (107, 64, 28, 128), (112, 128, 144, 128)]
        fill_color = random.choice(earth_colors)
    
    # Draw 3 polygons per layer
    for _ in range(3):
        cx = random.randint(50, 718)
        cy = random.randint(50, 718)
        radius = random.randint(100, 400)
        num_points = random.randint(8, 20)
        points = generate_polygon(cx, cy, radius, num_points)
        draw_temp.polygon(points, fill=fill_color)
    
    img.alpha_composite(temp)

# Convert to RGB for saving (remove alpha channel)
final_img = img.convert('RGB')
final_img.save('out.png')