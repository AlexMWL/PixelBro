import numpy as np
from PIL import Image, ImageDraw
import random
import math

width = 768
height = 768
img = Image.new('RGB', (width, height), color=(30, 25, 15))
draw = ImageDraw.Draw(img)

noise_grid_size = 16
noise_grid = np.random.uniform(-0.5, 0.5, (noise_grid_size, noise_grid_size))

noise_map = np.zeros((width, height))
cell_size = width // noise_grid_size

for i in range(width):
    for j in range(height):
        x_cell = i // cell_size
        y_cell = j // cell_size
        dx = (i % cell_size) / cell_size
        dy = (j % cell_size) / cell_size
        
        corners = [
            noise_grid[x_cell, y_cell],
            noise_grid[min(x_cell + 1, noise_grid_size - 1), y_cell],
            noise_grid[x_cell, min(y_cell + 1, noise_grid_size - 1)],
            noise_grid[min(x_cell + 1, noise_grid_size - 1), min(y_cell + 1, noise_grid_size - 1)]
        ]
        
        top = corners[0] * (1 - dx) + corners[1] * dx
        bottom = corners[2] * (1 - dx) + corners[3] * dx
        noise_map[i, j] = top * (1 - dy) + bottom * dy

grid_size = 15
light_color = (230, 200, 160)
dark_color = (140, 110, 80)

for i in range(grid_size):
    for j in range(grid_size):
        x_base = int(i * width / grid_size)
        y_base = int(j * height / grid_size)
        
        dx_noise = noise_map[x_base, y_base] * 25
        dy_noise = noise_map[(x_base + 40) % width, (y_base + 40) % height] * 25
        
        x_pos = max(0, min(width - 1, x_base + int(dx_noise)))
        y_pos = max(0, min(height - 1, y_base + int(dy_noise)))
        
        size = 8 + int((noise_map[x_pos, y_pos] * 3) % 25)
        n_val = (noise_map[(x_pos // 6) % width, (y_pos // 6) % height] + 0.5) * 2
        
        r = int(light_color[0] * (1 - n_val) + dark_color[0] * n_val)
        g = int(light_color[1] * (1 - n_val) + dark_color[1] * n_val)
        b = int(light_color[2] * (1 - n_val) + dark_color[2] * n_val)
        
        num_vertices = random.randint(5, 7)
        points = []
        for k in range(num_vertices):
            angle = math.pi * 2 * k / num_vertices
            radius = size + noise_map[(x_pos + k*10) % width, (y_pos + k*10) % height] * 3.5
            if radius < 1:
                radius = 1
            x_pt = x_pos + radius * math.cos(angle)
            y_pt = y_pos + radius * math.sin(angle)
            points.append((x_pt, y_pt))
        
        draw.polygon(points, fill=(r, g, b))
        
        smaller_points = []
        for (px, py) in points:
            dx = px - x_pos
            dy = py - y_pos
            scaled_x = x_pos + dx * 0.85
            scaled_y = y_pos + dy * 0.85
            smaller_points.append((scaled_x, scaled_y))
        draw.polygon(smaller_points, fill=(int(r*0.7), int(g*0.7), int(b*0.7)))

for _ in range(8):
    x = random.randint(10, width - 10)
    y = random.randint(10, height - 10)
    if noise_map[x, y] > 0.4:
        pulse_size = random.randint(1, 3)
        draw.ellipse(
            (x - pulse_size, y - pulse_size, x + pulse_size, y + pulse_size),
            fill=(230, 210, 160)
        )

img.save('out.png')